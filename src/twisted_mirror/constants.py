from __future__ import annotations

APP_NAME = "Twisted Mirror"
APP_VERSION = "1.0.0"
ORGANIZATION_NAME = "Twisted Mirror"

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
LAYOUT_KEYWORD = "TwistedMirror.Layout"
LAYOUT_OWNER = "@twisted-mirror-layout"
MANIFEST_KEYWORD = "Twisted Mirror Manifest"
DATA_KEYWORD = "Twisted Mirror Data"
MANIFEST_SCHEMA = "twisted-mirror-capsule"
LEGACY_FORMAT_VERSION = 1
FORMAT_VERSION = 2
PASSWORD_SLOT_FORMAT_VERSION = 3
SUPPORTED_FORMAT_VERSIONS = {
    LEGACY_FORMAT_VERSION,
    FORMAT_VERSION,
    PASSWORD_SLOT_FORMAT_VERSION,
}
STANDARD_PROFILE = "standard_text"
PRIVATE_PROFILE = "private_text"
PRIVATE_CHUNK_TYPE = b"tmDc"
PRIVATE_MAGIC = b"TMDC"
PRIVATE_HEADER_VERSION = 1
ENCRYPTED_PACKAGE_MAGIC = b"TMP1"

DEFAULT_CHUNK_TEXT_BYTES = 512 * 1024
MIN_CHUNK_TEXT_BYTES = 64 * 1024
MAX_CHUNK_TEXT_BYTES = 1024 * 1024
DEFAULT_MAX_TARGET_BYTES = 512 * 1024 * 1024
MAX_MANIFEST_TEXT_BYTES = 1024 * 1024
MAX_PNG_CHUNK_BYTES = 1024 * 1024 * 1024
MAX_PNG_CHUNKS = 1_000_000

ARGON2_MEMORY_KIB = 64 * 1024
ARGON2_ITERATIONS = 3
ARGON2_LANES = 4
ARGON2_SALT_BYTES = 16
AES_GCM_NONCE_BYTES = 12

IMAGE_TARGET_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
}

TEXT_TARGET_SUFFIXES = {
    ".txt",
    ".md",
    ".markdown",
    ".log",
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".xml",
    ".yaml",
    ".yml",
    ".ini",
    ".cfg",
    ".conf",
}

RTF_TARGET_SUFFIXES = {".rtf"}

EBOOK_TARGET_SUFFIXES = {".epub", ".fb2", ".fb2.zip"}

PDF_TARGET_SUFFIXES = {".pdf"}

DJVU_TARGET_SUFFIXES = {".djvu", ".djv"}

AUDIO_TARGET_SUFFIXES = {
    ".mp3",
    ".ogg",
    ".opus",
    ".wav",
    ".flac",
    ".m4a",
    ".aac",
    ".wma",
}

VIDEO_TARGET_SUFFIXES = {
    ".mp4",
    ".m4v",
}

ADDITIONAL_VIDEO_SUFFIXES = {".mkv", ".webm", ".mov"}
ADDITIONAL_IMAGE_SUFFIXES = {".avif", ".heic"}
ARCHIVE_TARGET_SUFFIXES = {".zip", ".rar", ".7z", ".tar", ".tar.gz", ".tar.xz", ".tar.zst"}
OFFICE_TARGET_SUFFIXES = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}

SUPPORTED_TARGET_SUFFIXES = (
    IMAGE_TARGET_SUFFIXES
    | TEXT_TARGET_SUFFIXES
    | RTF_TARGET_SUFFIXES
    | EBOOK_TARGET_SUFFIXES
    | PDF_TARGET_SUFFIXES
    | DJVU_TARGET_SUFFIXES
    | AUDIO_TARGET_SUFFIXES
    | VIDEO_TARGET_SUFFIXES
    | ADDITIONAL_VIDEO_SUFFIXES
    | ADDITIONAL_IMAGE_SUFFIXES
    | ARCHIVE_TARGET_SUFFIXES
    | OFFICE_TARGET_SUFFIXES
)

TWISTED_SUFFIX_PATTERN = r"(?:-twm(?:-\d+)?|[_-]twisted)$"
