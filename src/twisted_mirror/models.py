from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ChunkInfo:
    index: int
    start: int
    length: int
    type_code: bytes
    data_offset: int
    crc_offset: int
    end: int
    stored_crc: int
    calculated_crc: int
    spans: tuple[tuple[int, int], ...] = ()
    inline_data: bytes | None = None

    @property
    def crc_valid(self) -> bool:
        return self.stored_crc == self.calculated_crc

    @property
    def type_name(self) -> str:
        return self.type_code.decode("ascii", errors="replace")


@dataclass(frozen=True)
class PngInfo:
    path: Path
    size: int
    width: int
    height: int
    bit_depth: int
    color_type: int
    chunks: tuple[ChunkInfo, ...]
    iend_offset: int
    animated: bool


@dataclass(frozen=True)
class TargetMetadata:
    name: str
    mime: str
    size: int
    sha256: str
    kind: str = "image"
    extension: str = ""
    width: int = 0
    height: int = 0
    image_format: str = ""
    frame_count: int = 1
    text_encoding: str = ""
    newline_style: str = ""
    audio_format: str = ""
    audio_codec: str = ""
    duration_ms: int = 0
    sample_rate: int = 0
    channels: int = 0
    ebook_title: str = ""
    ebook_authors: tuple[str, ...] = ()
    ebook_language: str = ""
    chapter_count: int = 0
    ebook_format: str = ""
    document_format: str = ""
    page_count: int = 0
    video_format: str = ""
    video_codec: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "mime": self.mime,
            "size": self.size,
            "sha256": self.sha256,
            "kind": self.kind,
            "extension": self.extension,
            "width": self.width,
            "height": self.height,
            "image_format": self.image_format,
            "frame_count": self.frame_count,
            "text_encoding": self.text_encoding,
            "newline_style": self.newline_style,
            "audio_format": self.audio_format,
            "audio_codec": self.audio_codec,
            "duration_ms": self.duration_ms,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "ebook_title": self.ebook_title,
            "ebook_authors": list(self.ebook_authors),
            "ebook_language": self.ebook_language,
            "chapter_count": self.chapter_count,
            "ebook_format": self.ebook_format,
            "document_format": self.document_format,
            "page_count": self.page_count,
            "video_format": self.video_format,
            "video_codec": self.video_codec,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> TargetMetadata:
        kind = str(value.get("kind", "")).lower()
        if not kind:
            kind = "image" if value.get("image_format") or value.get("width") else "binary"
        authors = value.get("ebook_authors", ())
        if isinstance(authors, str):
            authors = [authors]
        return cls(
            name=str(value["name"]),
            mime=str(value["mime"]),
            size=int(value["size"]),
            sha256=str(value["sha256"]),
            kind=kind,
            extension=str(value.get("extension", Path(str(value["name"])).suffix.lower())),
            width=int(value.get("width", 0)),
            height=int(value.get("height", 0)),
            image_format=str(value.get("image_format", "UNKNOWN")),
            frame_count=int(value.get("frame_count", 1)),
            text_encoding=str(value.get("text_encoding", "")),
            newline_style=str(value.get("newline_style", "")),
            audio_format=str(value.get("audio_format", "")),
            audio_codec=str(value.get("audio_codec", "")),
            duration_ms=int(value.get("duration_ms", 0)),
            sample_rate=int(value.get("sample_rate", 0)),
            channels=int(value.get("channels", 0)),
            ebook_title=str(value.get("ebook_title", "")),
            ebook_authors=tuple(str(item) for item in authors),
            ebook_language=str(value.get("ebook_language", "")),
            chapter_count=int(value.get("chapter_count", 0)),
            ebook_format=str(value.get("ebook_format", "")),
            document_format=str(value.get("document_format", "")),
            page_count=int(value.get("page_count", 0)),
            video_format=str(value.get("video_format", "")),
            video_codec=str(value.get("video_codec", "")),
        )


@dataclass(frozen=True)
class BuildOptions:
    profile: str
    chunk_text_bytes: int
    compression: str = "auto"
    password: str | None = None
    hide_encrypted_details: bool = True
    max_target_bytes: int = 512 * 1024 * 1024
    allow_generic: bool = False


@dataclass
class CapsuleInspection:
    capsule_id: str
    manifest: dict[str, Any]
    status: str
    encrypted: bool
    profile: str
    expected_parts: int
    found_parts: int
    missing_parts: list[int] = field(default_factory=list)
    duplicate_parts: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def valid_payload(self) -> bool:
        return not self.errors and not self.missing_parts and not self.duplicate_parts


@dataclass(frozen=True)
class DecodedCapsule:
    data: bytes
    target: TargetMetadata
    manifest: dict[str, Any]


@dataclass(frozen=True)
class DecodedCapsuleFile:
    path: Path
    target: TargetMetadata
    manifest: dict[str, Any]


@dataclass(frozen=True)
class OperationResult:
    output_path: Path | None
    message: str
    details: dict[str, Any] = field(default_factory=dict)
