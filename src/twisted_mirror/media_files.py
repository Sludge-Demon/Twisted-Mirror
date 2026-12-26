from __future__ import annotations

import codecs
import hashlib
import html
import mimetypes
import os
import re
import struct
import wave
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from PIL import Image, UnidentifiedImageError

from .constants import (
    ADDITIONAL_IMAGE_SUFFIXES,
    ADDITIONAL_VIDEO_SUFFIXES,
    ARCHIVE_TARGET_SUFFIXES,
    DJVU_TARGET_SUFFIXES,
    EBOOK_TARGET_SUFFIXES,
    IMAGE_TARGET_SUFFIXES,
    OFFICE_TARGET_SUFFIXES,
    PDF_TARGET_SUFFIXES,
    RTF_TARGET_SUFFIXES,
    SUPPORTED_TARGET_SUFFIXES,
    TEXT_TARGET_SUFFIXES,
    VIDEO_TARGET_SUFFIXES,
)
from .errors import IntegrityError, TargetValidationError
from .models import TargetMetadata

_READ_BLOCK = 1024 * 1024
_TEXT_SAMPLE_BYTES = 512 * 1024
_MAX_EPUB_FILES = 20_000
_MAX_EPUB_EXPANDED_BYTES = 256 * 1024 * 1024
_MAX_INTERNAL_BOOK_BYTES = 64 * 1024 * 1024
_MAX_FB2_ARCHIVE_FILES = 100
_XML_NAMESPACES = {
    "container": "urn:oasis:names:tc:opendocument:xmlns:container",
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
}


@dataclass(frozen=True)
class TextDocument:
    text: str
    encoding: str
    newline_style: str


@dataclass(frozen=True)
class EpubChapter:
    title: str
    text: str


@dataclass(frozen=True)
class EpubDocument:
    title: str
    authors: tuple[str, ...]
    language: str
    chapters: tuple[EpubChapter, ...]


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(_READ_BLOCK):
            digest.update(block)
    return digest.hexdigest()


def detect_text_encoding(data: bytes) -> str:
    if data.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if data.startswith(codecs.BOM_UTF32_LE):
        return "utf-32"
    if data.startswith(codecs.BOM_UTF32_BE):
        return "utf-32"
    if data.startswith(codecs.BOM_UTF16_LE):
        return "utf-16"
    if data.startswith(codecs.BOM_UTF16_BE):
        return "utf-16"
    try:
        data.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    if data:
        even_nulls = data[0::2].count(0)
        odd_nulls = data[1::2].count(0)
        threshold = max(2, len(data) // 10)
        if odd_nulls >= threshold and even_nulls < threshold // 2:
            return "utf-16-le"
        if even_nulls >= threshold and odd_nulls < threshold // 2:
            return "utf-16-be"
    return "windows-1252"


def newline_style(text: str) -> str:
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    cr = text.count("\r") - crlf
    present = [("CRLF", crlf), ("LF", lf), ("CR", cr)]
    used = [name for name, count in present if count]
    if not used:
        return "None"
    return used[0] if len(used) == 1 else "Mixed"


def read_text_document(path: str | os.PathLike[str], max_bytes: int) -> TextDocument:
    source = Path(path).resolve()
    size = source.stat().st_size
    if size > max_bytes:
        raise TargetValidationError(
            f"Text document is {size:,} bytes; the configured limit is {max_bytes:,} bytes."
        )
    data = source.read_bytes()
    encoding = detect_text_encoding(data[:_TEXT_SAMPLE_BYTES])
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as exc:
        raise TargetValidationError(
            f"Text document could not be decoded as {encoding}: {exc}"
        ) from exc
    return TextDocument(text=text, encoding=encoding, newline_style=newline_style(text))


_RTF_DESTINATIONS = {
    "author", "colortbl", "comment", "creatim", "datastore", "filetbl",
    "fonttbl", "footer", "footerf", "footerl", "footerr", "header",
    "headerf", "headerl", "headerr", "info", "listtable", "listoverridetable",
    "object", "operator", "pict", "private", "revtbl", "stylesheet",
    "themedata", "title", "xmlnstbl",
}
_RTF_TEXT_CONTROLS = {
    "bullet": "•", "emdash": "—", "emspace": "\u2003", "endash": "–",
    "enspace": "\u2002", "line": "\n", "lquote": "‘", "page": "\n\n",
    "par": "\n", "qmspace": "\u2005", "rquote": "’", "tab": "\t",
}


def _rtf_plain_text(data: bytes) -> str:
    """Extract readable Unicode text without executing or preserving RTF objects."""

    if not data.lstrip().startswith(b"{\\rtf"):
        raise TargetValidationError("RTF signature is missing.")
    source = data.decode("latin-1")
    output: list[str] = []
    states: list[dict[str, int | bool]] = [{"skip": False, "uc": 1}]
    fallback = 0
    cursor = 0
    while cursor < len(source):
        character = source[cursor]
        state = states[-1]
        if character == "{":
            states.append(dict(state))
            cursor += 1
            continue
        if character == "}":
            if len(states) > 1:
                states.pop()
            cursor += 1
            continue
        if character != "\\":
            cursor += 1
            if character in "\r\n" or bool(state["skip"]):
                continue
            if fallback:
                fallback -= 1
            else:
                output.append(character)
            continue

        cursor += 1
        if cursor >= len(source):
            break
        symbol = source[cursor]
        if symbol in "\\{}":
            cursor += 1
            if not bool(state["skip"]):
                if fallback:
                    fallback -= 1
                else:
                    output.append(symbol)
            continue
        if symbol == "*":
            state["skip"] = True
            cursor += 1
            continue
        if symbol == "'" and cursor + 2 < len(source):
            token = source[cursor + 1 : cursor + 3]
            cursor += 3
            try:
                decoded = bytes([int(token, 16)]).decode("windows-1252")
            except (ValueError, UnicodeDecodeError):
                decoded = "�"
            if not bool(state["skip"]):
                if fallback:
                    fallback -= 1
                else:
                    output.append(decoded)
            continue
        if not symbol.isalpha():
            cursor += 1
            if not bool(state["skip"]) and symbol == "~":
                output.append("\u00a0")
            continue

        start = cursor
        while cursor < len(source) and source[cursor].isalpha():
            cursor += 1
        word = source[start:cursor]
        sign = 1
        if cursor < len(source) and source[cursor] in "+-":
            sign = -1 if source[cursor] == "-" else 1
            cursor += 1
        number_start = cursor
        while cursor < len(source) and source[cursor].isdigit():
            cursor += 1
        number = (
            sign * int(source[number_start:cursor])
            if cursor > number_start
            else None
        )
        if cursor < len(source) and source[cursor] == " ":
            cursor += 1

        if word in _RTF_DESTINATIONS:
            state["skip"] = True
        elif word == "uc" and number is not None:
            state["uc"] = max(0, min(16, number))
        elif word == "u" and number is not None and not bool(state["skip"]):
            codepoint = number if number >= 0 else number + 65536
            output.append(chr(codepoint) if 0 <= codepoint <= 0x10FFFF else "�")
            fallback = int(state["uc"])
        elif word == "bin" and number is not None:
            cursor = min(len(source), cursor + max(0, number))
        elif not bool(state["skip"]) and word in _RTF_TEXT_CONTROLS:
            output.append(_RTF_TEXT_CONTROLS[word])

    value = "".join(output).replace("\x00", "")
    value = re.sub(r"[ \t]+\n", "\n", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip() + ("\n" if value.strip() else "")


def read_rtf_document(path: str | os.PathLike[str]) -> TextDocument:
    source = Path(path).resolve()
    size = source.stat().st_size
    if size > _MAX_INTERNAL_BOOK_BYTES:
        raise TargetValidationError("RTF exceeds the 64 MiB internal-reader limit.")
    text = _rtf_plain_text(source.read_bytes())
    return TextDocument(text=text, encoding="RTF", newline_style="Reflowed")


def _safe_epub_members(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    members = archive.infolist()
    if len(members) > _MAX_EPUB_FILES:
        raise IntegrityError("EPUB contains too many files.")
    expanded = sum(max(0, item.file_size) for item in members)
    if expanded > _MAX_EPUB_EXPANDED_BYTES:
        raise IntegrityError("EPUB expanded size exceeds the safety limit.")
    result: dict[str, zipfile.ZipInfo] = {}
    for item in members:
        path = PurePosixPath(item.filename)
        if path.is_absolute() or ".." in path.parts:
            raise IntegrityError("EPUB contains an unsafe member path.")
        result[item.filename] = item
    return result


def _epub_package(
    path: Path,
) -> tuple[zipfile.ZipFile, dict[str, zipfile.ZipInfo], str, ElementTree.Element]:
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise TargetValidationError(f"EPUB is not a readable ZIP container: {exc}") from exc
    try:
        members = _safe_epub_members(archive)
        if "mimetype" not in members:
            raise IntegrityError("EPUB has no mimetype file.")
        if archive.read("mimetype")[:128].strip() != b"application/epub+zip":
            raise IntegrityError("EPUB mimetype is invalid.")
        container_name = "META-INF/container.xml"
        if container_name not in members:
            raise IntegrityError("EPUB has no META-INF/container.xml file.")
        container = ElementTree.fromstring(archive.read(container_name))
        rootfile = container.find(".//container:rootfile", _XML_NAMESPACES)
        if rootfile is None:
            raise IntegrityError("EPUB container does not identify a package document.")
        package_name = str(rootfile.attrib.get("full-path", ""))
        if not package_name or package_name not in members:
            raise IntegrityError("EPUB package document is missing.")
        package = ElementTree.fromstring(archive.read(package_name))
        return archive, members, package_name, package
    except Exception:
        archive.close()
        raise


class _ReadableHtml(HTMLParser):
    _BLOCK_TAGS = {
        "address", "article", "aside", "blockquote", "br", "div", "figcaption",
        "figure", "footer", "h1", "h2", "h3", "h4", "h5", "h6", "header",
        "hr", "li", "main", "nav", "ol", "p", "pre", "section", "table",
        "tr", "ul",
    }
    _SKIP_TAGS = {"script", "style", "noscript", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip_depth = 0
        self.title = ""
        self._heading_depth = 0
        self._heading_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            self.skip_depth += 1
        if self.skip_depth:
            return
        if tag in self._BLOCK_TAGS:
            self.parts.append("\n")
        if tag in {"h1", "h2", "h3"} and not self.title:
            self._heading_depth += 1

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS and self.skip_depth:
            self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if tag in self._BLOCK_TAGS:
            self.parts.append("\n")
        if tag in {"h1", "h2", "h3"} and self._heading_depth:
            self._heading_depth -= 1
            if not self._heading_depth and self._heading_parts:
                self.title = " ".join(self._heading_parts).strip()

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        self.parts.append(data)
        if self._heading_depth:
            self._heading_parts.append(data)

    def readable_text(self) -> str:
        value = html.unescape("".join(self.parts)).replace("\xa0", " ")
        value = re.sub(r"[ \t]+", " ", value)
        value = re.sub(r" *\n *", "\n", value)
        value = re.sub(r"\n{3,}", "\n\n", value)
        return value.strip()


def read_epub_document(path: str | os.PathLike[str]) -> EpubDocument:
    source = Path(path).resolve()
    archive, members, package_name, package = _epub_package(source)
    try:
        title = package.findtext(".//dc:title", default=source.stem, namespaces=_XML_NAMESPACES)
        language = package.findtext(".//dc:language", default="", namespaces=_XML_NAMESPACES)
        authors = tuple(
            item.text.strip()
            for item in package.findall(".//dc:creator", _XML_NAMESPACES)
            if item.text and item.text.strip()
        )
        manifest: dict[str, tuple[str, str]] = {}
        for item in package.findall(".//opf:manifest/opf:item", _XML_NAMESPACES):
            item_id = str(item.attrib.get("id", ""))
            href = str(item.attrib.get("href", ""))
            media_type = str(item.attrib.get("media-type", ""))
            if item_id and href:
                manifest[item_id] = (href, media_type)
        package_dir = PurePosixPath(package_name).parent
        chapters: list[EpubChapter] = []
        for position, itemref in enumerate(
            package.findall(".//opf:spine/opf:itemref", _XML_NAMESPACES), start=1
        ):
            item = manifest.get(str(itemref.attrib.get("idref", "")))
            if item is None:
                continue
            href, media_type = item
            if media_type not in {"application/xhtml+xml", "text/html"}:
                continue
            href_path = PurePosixPath(unquote(urlsplit(href).path))
            if href_path.is_absolute() or ".." in href_path.parts:
                continue
            member_name = str(package_dir.joinpath(href_path))
            if member_name not in members:
                continue
            raw = archive.read(member_name)
            encoding = detect_text_encoding(raw[:_TEXT_SAMPLE_BYTES])
            parser = _ReadableHtml()
            try:
                parser.feed(raw.decode(encoding, errors="replace"))
            except (UnicodeError, ValueError):
                continue
            text = parser.readable_text()
            if text:
                chapters.append(
                    EpubChapter(parser.title or f"Chapter {position}", text)
                )
        if not chapters:
            raise IntegrityError("EPUB has no readable spine documents.")
        return EpubDocument(
            title=(title or source.stem).strip(),
            authors=authors,
            language=(language or "").strip(),
            chapters=tuple(chapters),
        )
    finally:
        archive.close()


def target_extension(path: str | os.PathLike[str]) -> str:
    """Keep compound ebook and archive suffixes intact."""

    name = Path(path).name.lower()
    for suffix in (".fb2.zip", ".tar.gz", ".tar.xz", ".tar.zst"):
        if name.endswith(suffix):
            return suffix
    return Path(name).suffix


def _safe_xml_root(data: bytes, label: str) -> ElementTree.Element:
    sample_encoding = detect_text_encoding(data[:_TEXT_SAMPLE_BYTES])
    sample = data[:_TEXT_SAMPLE_BYTES].decode(sample_encoding, errors="ignore").upper()
    if "<!DOCTYPE" in sample or "<!ENTITY" in sample:
        raise IntegrityError(f"{label} contains a prohibited DTD or entity declaration.")
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise IntegrityError(f"{label} XML is malformed: {exc}") from exc


def _fb2_bytes(path: Path) -> bytes:
    suffix = target_extension(path)
    if suffix == ".fb2":
        if path.stat().st_size > _MAX_INTERNAL_BOOK_BYTES:
            raise IntegrityError("FB2 exceeds the 64 MiB internal-reader limit.")
        return path.read_bytes()
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise IntegrityError(f"Compressed FB2 is not a readable ZIP: {exc}") from exc
    with archive:
        members = archive.infolist()
        if len(members) > _MAX_FB2_ARCHIVE_FILES:
            raise IntegrityError("Compressed FB2 contains too many files.")
        candidates: list[zipfile.ZipInfo] = []
        for item in members:
            member_path = PurePosixPath(item.filename)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise IntegrityError("Compressed FB2 contains an unsafe member path.")
            if not item.is_dir() and item.filename.lower().endswith(".fb2"):
                candidates.append(item)
        if len(candidates) != 1:
            raise IntegrityError("Compressed FB2 must contain exactly one .fb2 document.")
        member = candidates[0]
        if member.file_size > _MAX_INTERNAL_BOOK_BYTES:
            raise IntegrityError("Expanded FB2 exceeds the 64 MiB internal-reader limit.")
        data = archive.read(member)
        if len(data) != member.file_size:
            raise IntegrityError("Compressed FB2 member is truncated.")
        return data


def _local_name(element: ElementTree.Element) -> str:
    return str(element.tag).rsplit("}", 1)[-1].lower()


def _first_descendant(element: ElementTree.Element, name: str) -> ElementTree.Element | None:
    return next((item for item in element.iter() if _local_name(item) == name), None)


def _element_text(element: ElementTree.Element | None) -> str:
    if element is None:
        return ""
    return re.sub(r"\s+", " ", "".join(element.itertext())).strip()


def _fb2_section_text(section: ElementTree.Element) -> str:
    blocks: list[str] = []
    for item in section.iter():
        name = _local_name(item)
        if name in {"p", "subtitle", "v", "text-author"}:
            text = _element_text(item)
            if text:
                blocks.append(text)
        elif name == "empty-line":
            blocks.append("")
    value = "\n\n".join(blocks)
    return re.sub(r"\n{3,}", "\n\n", value).strip()


def read_fb2_document(path: str | os.PathLike[str]) -> EpubDocument:
    source = Path(path).resolve()
    root = _safe_xml_root(_fb2_bytes(source), "FB2")
    if _local_name(root) != "fictionbook":
        raise IntegrityError("FB2 root element is not FictionBook.")

    description = _first_descendant(root, "description")
    title_info = _first_descendant(description, "title-info") if description is not None else None
    title = _element_text(_first_descendant(title_info, "book-title")) or source.stem
    language = _element_text(_first_descendant(title_info, "lang"))
    authors: list[str] = []
    if title_info is not None:
        for author in (item for item in title_info if _local_name(item) == "author"):
            parts = [
                _element_text(_first_descendant(author, name))
                for name in ("first-name", "middle-name", "last-name", "nickname")
            ]
            value = " ".join(part for part in parts if part)
            if value:
                authors.append(value)

    chapters: list[EpubChapter] = []
    bodies = [item for item in root if _local_name(item) == "body"]
    for body_number, body in enumerate(bodies, start=1):
        sections = [item for item in body if _local_name(item) == "section"]
        if not sections:
            text = _fb2_section_text(body)
            if text:
                chapters.append(EpubChapter(f"Part {body_number}", text))
            continue
        for chapter_number, section in enumerate(sections, start=1):
            heading = _element_text(
                next((item for item in section if _local_name(item) == "title"), None)
            )
            text = _fb2_section_text(section)
            if text:
                chapters.append(
                    EpubChapter(heading or f"Chapter {chapter_number}", text)
                )
    if not chapters:
        raise IntegrityError("FB2 contains no readable body text.")
    return EpubDocument(
        title=title,
        authors=tuple(authors),
        language=language,
        chapters=tuple(chapters),
    )


def _pdf_metadata(path: Path) -> dict[str, Any]:
    with path.open("rb") as stream:
        header = stream.read(1024)
    marker = header.find(b"%PDF-")
    if marker < 0:
        raise TargetValidationError("PDF signature is missing from the first 1024 bytes.")
    return {"document_format": "PDF", "page_count": 0}


def _djvu_metadata(path: Path) -> dict[str, Any]:
    with path.open("rb") as stream:
        header = stream.read(16)
    if len(header) < 16 or header[:8] != b"AT&TFORM" or header[12:16] not in {b"DJVU", b"DJVM"}:
        raise TargetValidationError("DjVu signature is invalid.")
    return {"document_format": "DjVu", "page_count": 0}


def _iter_mp4_boxes(stream: Any, start: int, end: int):
    cursor = start
    count = 0
    while cursor + 8 <= end:
        count += 1
        if count > 100_000:
            raise TargetValidationError("MP4 contains an unreasonable number of boxes.")
        stream.seek(cursor)
        header = stream.read(8)
        if len(header) != 8:
            raise TargetValidationError("MP4 box header is truncated.")
        size, box_type = struct.unpack(">I4s", header)
        header_size = 8
        if size == 1:
            extended = stream.read(8)
            if len(extended) != 8:
                raise TargetValidationError("MP4 extended box size is truncated.")
            size = struct.unpack(">Q", extended)[0]
            header_size = 16
        elif size == 0:
            size = end - cursor
        if size < header_size or cursor + size > end:
            raise TargetValidationError("MP4 box size is invalid.")
        yield box_type, cursor + header_size, size - header_size
        cursor += size


def _mp4_metadata(path: Path) -> dict[str, Any]:
    size = path.stat().st_size
    brand = ""
    duration_ms = 0
    width = 0
    height = 0
    with path.open("rb") as stream:
        moov: tuple[int, int] | None = None
        for box_type, payload_start, payload_size in _iter_mp4_boxes(stream, 0, size):
            if box_type == b"ftyp":
                stream.seek(payload_start)
                brand = stream.read(min(4, payload_size)).decode("ascii", errors="replace")
            elif box_type == b"moov":
                moov = (payload_start, payload_size)
        if not brand:
            raise TargetValidationError("MP4 has no ftyp box.")
        if moov:
            moov_start, moov_size = moov
            for box_type, payload_start, payload_size in _iter_mp4_boxes(
                stream, moov_start, moov_start + moov_size
            ):
                if box_type == b"mvhd" and payload_size >= 20:
                    stream.seek(payload_start)
                    payload = stream.read(min(payload_size, 40))
                    if payload and payload[0] == 1 and len(payload) >= 32:
                        timescale = struct.unpack(">I", payload[20:24])[0]
                        duration = struct.unpack(">Q", payload[24:32])[0]
                    elif len(payload) >= 20:
                        timescale = struct.unpack(">I", payload[12:16])[0]
                        duration = struct.unpack(">I", payload[16:20])[0]
                    else:
                        timescale = duration = 0
                    if timescale:
                        duration_ms = round(duration * 1000 / timescale)
                elif box_type == b"trak":
                    for child_type, child_start, child_size in _iter_mp4_boxes(
                        stream, payload_start, payload_start + payload_size
                    ):
                        if child_type != b"tkhd" or child_size < 8:
                            continue
                        stream.seek(child_start + child_size - 8)
                        dimensions = stream.read(8)
                        if len(dimensions) == 8:
                            track_width, track_height = struct.unpack(">II", dimensions)
                            width = max(width, track_width >> 16)
                            height = max(height, track_height >> 16)
    return {
        "video_format": f"MP4 ({brand})",
        "video_codec": "Container-defined",
        "duration_ms": duration_ms,
        "width": width,
        "height": height,
    }


def _audio_metadata(path: Path, suffix: str) -> dict[str, Any]:
    names = {
        ".mp3": ("MP3", "MPEG Layer III"),
        ".ogg": ("Ogg", "Vorbis/Opus"),
        ".opus": ("Ogg", "Opus"),
        ".wav": ("WAVE", "PCM"),
        ".flac": ("FLAC", "FLAC"),
        ".m4a": ("MPEG-4 Audio", "AAC/ALAC"),
        ".aac": ("AAC", "AAC"),
        ".wma": ("Windows Media", "WMA"),
    }
    audio_format, codec = names.get(suffix, (suffix.lstrip(".").upper(), "Unknown"))
    result: dict[str, Any] = {
        "audio_format": audio_format,
        "audio_codec": codec,
        "duration_ms": 0,
        "sample_rate": 0,
        "channels": 0,
    }
    if suffix == ".wav":
        try:
            with wave.open(str(path), "rb") as stream:
                rate = stream.getframerate()
                frames = stream.getnframes()
                result.update(
                    {
                        "sample_rate": rate,
                        "channels": stream.getnchannels(),
                        "duration_ms": round(frames * 1000 / rate) if rate else 0,
                    }
                )
        except (OSError, EOFError, wave.Error):
            pass
    return result


_ARCHIVE_MAGIC = {
    ".rar": (b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00"),
    ".7z": (b"7z\xbc\xaf'\x1c",),
    ".tar.gz": (b"\x1f\x8b\x08",),
    ".tar.xz": (b"\xfd7zXZ\x00",),
    ".tar.zst": (b"\x28\xb5\x2f\xfd",),
}


def _looks_like_zip(path: Path, header: bytes) -> bool:
    if not header.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return False
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - (65535 + 22)))
        tail = stream.read(65535 + 22)
    position = len(tail)
    while (position := tail.rfind(b"PK\x05\x06", 0, position)) >= 0:
        if position + 22 > len(tail):
            continue
        disk, directory_disk = struct.unpack_from("<HH", tail, position + 4)
        comment_size = struct.unpack_from("<H", tail, position + 20)[0]
        if position + 22 + comment_size == len(tail):
            if disk not in {0, 0xffff} or directory_disk not in {0, 0xffff}:
                raise TargetValidationError("Split ZIP archives must be consolidated first.")
            return True
    return False


_OFFICE_MARKERS = {
    ".docx": "word/document.xml", ".xlsx": "xl/workbook.xml",
    ".pptx": "ppt/presentation.xml",
}
_ODF_MEDIA = {
    ".odt": b"application/vnd.oasis.opendocument.text",
    ".ods": b"application/vnd.oasis.opendocument.spreadsheet",
    ".odp": b"application/vnd.oasis.opendocument.presentation",
}


def _looks_like_office(path: Path, header: bytes, suffix: str) -> bool:
    if not _looks_like_zip(path, header):
        return False
    if suffix in _ODF_MEDIA:
        if len(header)<38 or header[30:38]!=b"mimetype":
            return False
        flags, method=struct.unpack_from("<HH",header,6)
        name_len,extra_len=struct.unpack_from("<HH",header,26)
        size=struct.unpack_from("<I",header,22)[0]
        start=30+name_len+extra_len
        return not flags&9 and method==0 and name_len==8 and size==len(_ODF_MEDIA[suffix]) and header[start:start+size]==_ODF_MEDIA[suffix]
    with path.open("rb") as stream:
        stream.seek(max(0,path.stat().st_size-65557))
        tail=stream.read(65557)
    position=len(tail)
    directory_size=None
    while (position:=tail.rfind(b"PK\x05\x06",0,position))>=0:
        if position+22<=len(tail) and position+22+int.from_bytes(tail[position+20:position+22],"little")==len(tail):
            directory_size=int.from_bytes(tail[position+12:position+16],"little")
            break
    # Cap the central directory before asking zipfile to enumerate it; none of
    # the archived document content is opened.
    if directory_size is None or directory_size>8*1024*1024:
        return False
    # zipfile looks for a ZIP64 locator by its magic even when the ordinary
    # fields are not sentinels. Do not let it override the bounded size.
    if position>=20 and tail[position-20:position-16]==b"PK\x06\x07":
        return False
    try:
        with zipfile.ZipFile(path) as package:
            return "[Content_Types].xml" in package.NameToInfo and _OFFICE_MARKERS[suffix] in package.NameToInfo
    except (OSError,ValueError,zipfile.BadZipFile):
        return False


def _looks_like_tar(header: bytes) -> bool:
    if len(header) < 512:
        return False
    if header == b"\0" * 1024:
        return True
    try:
        checksum = int(header[148:156].strip(b"\0 ") or b"-1", 8)
    except ValueError:
        return False
    return bool(header[0]) and checksum == sum(header[:148] + b" " * 8 + header[156:512])


def _typed_container(path: Path, suffix: str) -> None:
    """Recognize bounded headers; never enumerate archive members."""
    with path.open("rb") as stream:
        header = stream.read(1024)
    if suffix in _ARCHIVE_MAGIC:
        minimum = {".rar": 14, ".7z": 32, ".tar.gz": 18, ".tar.xz": 24, ".tar.zst": 6}
        valid = len(header) >= minimum[suffix] and header.startswith(_ARCHIVE_MAGIC[suffix])
    elif suffix in OFFICE_TARGET_SUFFIXES:
        valid = _looks_like_office(path, header, suffix)
    elif suffix == ".zip":
        valid = _looks_like_zip(path, header)
    elif suffix == ".tar":
        valid = _looks_like_tar(header)
    elif suffix in {".mkv", ".webm"}:
        valid = header.startswith(b"\x1a\x45\xdf\xa3") and (
            (b"webm" if suffix == ".webm" else b"matroska") in header
        )
    elif suffix == ".mov":
        valid = len(header) >= 16 and header[4:8] in {b"ftyp", b"moov", b"mdat", b"wide", b"free"}
    else:
        first_size = int.from_bytes(header[:4], "big")
        brands = [header[8:12], *(header[p:p+4] for p in range(16, min(first_size, len(header)), 4))]
        expected = {b"avif", b"avis"} if suffix == ".avif" else {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis"}
        valid = header[4:8] == b"ftyp" and first_size >= 16 and bool(expected.intersection(brands))
    if not valid:
        raise TargetValidationError(f"File does not have the expected {suffix} container signature.")


def inspect_target(
    path: str | os.PathLike[str], max_bytes: int, *, allow_generic: bool = False
) -> TargetMetadata:
    target_path = Path(path).resolve()
    if not target_path.is_file():
        raise TargetValidationError(f"Target file does not exist: {target_path}")
    suffix = target_extension(target_path)
    if suffix not in SUPPORTED_TARGET_SUFFIXES and not allow_generic:
        raise TargetValidationError(
            "Unsupported target type. Choose an image, text/RTF document, ebook, PDF, "
            "DjVu document, audio, video, archive, or office file. Use Add Files for other types."
        )
    size = target_path.stat().st_size
    if size > max_bytes:
        raise TargetValidationError(
            f"Target is {size:,} bytes; the configured limit is {max_bytes:,} bytes."
        )
    if size == 0 and suffix in SUPPORTED_TARGET_SUFFIXES and suffix not in TEXT_TARGET_SUFFIXES:
        raise TargetValidationError("Target file is empty.")
    if suffix in (ARCHIVE_TARGET_SUFFIXES | OFFICE_TARGET_SUFFIXES | ADDITIONAL_VIDEO_SUFFIXES | ADDITIONAL_IMAGE_SUFFIXES):
        _typed_container(target_path, suffix)
    digest = _file_digest(target_path)
    mime = mimetypes.guess_type(target_path.name)[0] or "application/octet-stream"
    common = {
        "name": target_path.name,
        "mime": mime,
        "size": size,
        "sha256": digest,
        "extension": suffix,
    }

    if suffix in ARCHIVE_TARGET_SUFFIXES or suffix in OFFICE_TARGET_SUFFIXES:
        return TargetMetadata(**common, kind="archive" if suffix in ARCHIVE_TARGET_SUFFIXES else "office")
    if suffix not in SUPPORTED_TARGET_SUFFIXES:
        return TargetMetadata(**common, kind="generic")
    if suffix in ADDITIONAL_VIDEO_SUFFIXES:
        return TargetMetadata(**common, kind="video", video_format=suffix[1:].upper())
    if suffix in ADDITIONAL_IMAGE_SUFFIXES:
        try:
            with Image.open(target_path) as image:
                width, height = image.size
        except (OSError, ValueError, Image.DecompressionBombError):
            width = height = 0
        return TargetMetadata(**common, kind="image", image_format=suffix[1:].upper(), width=width, height=height)

    if suffix in IMAGE_TARGET_SUFFIXES:
        try:
            with Image.open(target_path) as image:
                width, height = image.size
                image_format = str(image.format or "UNKNOWN")
                frame_count = int(getattr(image, "n_frames", 1))
                mime = Image.MIME.get(image_format) or mime
                image.verify()
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise TargetValidationError(f"Target is not a readable raster image: {exc}") from exc
        return TargetMetadata(
            **{**common, "mime": mime},
            kind="image",
            width=width,
            height=height,
            image_format=image_format,
            frame_count=frame_count,
        )

    if suffix in TEXT_TARGET_SUFFIXES:
        with target_path.open("rb") as stream:
            sample = stream.read(_TEXT_SAMPLE_BYTES)
        encoding = detect_text_encoding(sample)
        try:
            sample_text = sample.decode(encoding)
        except UnicodeDecodeError as exc:
            raise TargetValidationError(f"Target is not readable text: {exc}") from exc
        return TargetMetadata(
            **common,
            kind="text",
            text_encoding=encoding,
            newline_style=newline_style(sample_text),
        )

    if suffix in RTF_TARGET_SUFFIXES:
        document = read_rtf_document(target_path)
        return TargetMetadata(
            **{**common, "mime": "application/rtf"},
            kind="rtf",
            text_encoding=document.encoding,
            newline_style=document.newline_style,
            document_format="RTF",
        )

    if suffix in EBOOK_TARGET_SUFFIXES:
        try:
            document = (
                read_epub_document(target_path)
                if suffix == ".epub"
                else read_fb2_document(target_path)
            )
        except (IntegrityError, ElementTree.ParseError, OSError, zipfile.BadZipFile) as exc:
            label = "EPUB" if suffix == ".epub" else "FB2"
            raise TargetValidationError(f"Target is not a readable {label}: {exc}") from exc
        ebook_format = "EPUB" if suffix == ".epub" else "FB2"
        return TargetMetadata(
            **{
                **common,
                "mime": (
                    "application/epub+zip"
                    if suffix == ".epub"
                    else (
                        "application/fictionbook2+zip"
                        if suffix == ".fb2.zip"
                        else "application/x-fictionbook+xml"
                    )
                ),
            },
            kind="ebook",
            ebook_title=document.title,
            ebook_authors=document.authors,
            ebook_language=document.language,
            chapter_count=len(document.chapters),
            ebook_format=ebook_format,
        )

    if suffix in PDF_TARGET_SUFFIXES:
        return TargetMetadata(**common, kind="pdf", **_pdf_metadata(target_path))

    if suffix in DJVU_TARGET_SUFFIXES:
        return TargetMetadata(**common, kind="djvu", **_djvu_metadata(target_path))

    if suffix in VIDEO_TARGET_SUFFIXES:
        return TargetMetadata(**common, kind="video", **_mp4_metadata(target_path))

    audio = _audio_metadata(target_path, suffix)
    return TargetMetadata(**common, kind="audio", **audio)


def format_asset_detail(metadata: TargetMetadata) -> str:
    if metadata.kind in {"archive", "office", "generic"}:
        behavior = "extract only" if metadata.kind == "generic" else "external app"
        return f"{metadata.extension.lstrip('.').upper() or 'File'} · {metadata.size:,} bytes · {behavior}"
    if metadata.kind == "image":
        return (
            f"{metadata.width} × {metadata.height} · {metadata.image_format} · "
            f"{metadata.size:,} bytes"
        )
    if metadata.kind == "text":
        return f"{metadata.text_encoding or 'Text'} · {metadata.size:,} bytes"
    if metadata.kind == "rtf":
        return f"RTF · read-only internal text · {metadata.size:,} bytes"
    if metadata.kind == "ebook":
        chapters = f"{metadata.chapter_count} chapter"
        if metadata.chapter_count != 1:
            chapters += "s"
        return f"{metadata.ebook_format or 'Ebook'} · {chapters} · {metadata.size:,} bytes"
    if metadata.kind in {"pdf", "djvu"}:
        pages = f" · {metadata.page_count} pages" if metadata.page_count else ""
        availability = "" if metadata.kind == "pdf" else " · external viewer"
        return (
            f"{metadata.document_format or metadata.kind.upper()}{pages}{availability}"
            f" · {metadata.size:,} bytes"
        )
    if metadata.kind == "audio":
        duration = ""
        if metadata.duration_ms:
            seconds = metadata.duration_ms // 1000
            duration = f" · {seconds // 60:02d}:{seconds % 60:02d}"
        return (
            f"{metadata.audio_format or 'Audio'} · {metadata.audio_codec or 'Unknown'}"
            f"{duration} · {metadata.size:,} bytes"
        )
    if metadata.kind == "video":
        duration = ""
        if metadata.duration_ms:
            seconds = metadata.duration_ms // 1000
            duration = f" · {seconds // 60:02d}:{seconds % 60:02d}"
        dimensions = (
            f" · {metadata.width} × {metadata.height}"
            if metadata.width and metadata.height
            else ""
        )
        return (
            f"{metadata.video_format or 'Video'}{dimensions}{duration}"
            f" · {metadata.size:,} bytes"
        )
    return f"{metadata.mime} · {metadata.size:,} bytes"


def asset_type_label(kind: str) -> str:
    return {
        "image": "Image",
        "text": "Text",
        "rtf": "RTF",
        "ebook": "Ebook",
        "pdf": "PDF",
        "djvu": "DjVu",
        "audio": "Audio",
        "video": "Video",
        "archive": "Archive",
        "office": "Office document",
        "generic": "Generic file",
    }.get(kind, "File")
