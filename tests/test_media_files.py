from __future__ import annotations

import struct
import wave
import zipfile
from pathlib import Path

import pytest
from PySide6.QtCore import QUrl

from twisted_mirror.capsule import (
    decode_capsule,
    decode_capsule_to_path,
    inspect_capsules,
)
from twisted_mirror.errors import DecryptionError, TargetValidationError
from twisted_mirror.media_files import (
    inspect_target,
    read_epub_document,
    read_fb2_document,
    read_rtf_document,
    read_text_document,
)
from twisted_mirror.media_controller import MediaController
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images, remove_capsules


def make_epub(path: Path, *, encoded_spine_href: bool = False) -> Path:
    container = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
    package = """<?xml version="1.0" encoding="UTF-8"?>
<package version="3.0" xmlns="http://www.idpf.org/2007/opf" unique-identifier="book-id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="book-id">urn:test:mirror</dc:identifier>
    <dc:title>The Twisted Archive</dc:title>
    <dc:creator>Mirror Author</dc:creator>
    <dc:language>en</dc:language>
  </metadata>
  <manifest>
    <item id="one" href="chapter1.xhtml" media-type="application/xhtml+xml"/>
    <item id="two" href="chapter2.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="one"/><itemref idref="two"/></spine>
</package>"""
    if encoded_spine_href:
        package = package.replace("chapter1.xhtml", "chapter%201.xhtml")
    chapter_one = """<html xmlns="http://www.w3.org/1999/xhtml"><head><title>One</title></head><body><h1>First reflection</h1><p>A readable first chapter.</p><script>bad()</script></body></html>"""
    chapter_two = """<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>Second reflection</h1><p>The mirror turns again.</p></body></html>"""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OEBPS/content.opf", package)
        archive.writestr(
            "OEBPS/chapter 1.xhtml" if encoded_spine_href else "OEBPS/chapter1.xhtml",
            chapter_one,
        )
        archive.writestr("OEBPS/chapter2.xhtml", chapter_two)
    return path


def make_wav(path: Path) -> Path:
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(8_000)
        stream.writeframes(struct.pack("<h", 0) * 8_000)
    return path


def make_fb2(path: Path, *, compressed: bool = False) -> Path:
    content = b'''<?xml version="1.0" encoding="UTF-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description><title-info><book-title>Reflected Fiction</book-title>
    <author><first-name>Mirror</first-name><last-name>Writer</last-name></author>
    <lang>en</lang></title-info></description>
  <body><section><title><p>First surface</p></title>
    <p>A readable FB2 chapter.</p></section>
    <section><title><p>Second surface</p></title><p>The reflection continues.</p></section>
  </body>
</FictionBook>'''
    if compressed:
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("book.fb2", content)
    else:
        path.write_bytes(content)
    return path


def make_rtf(path: Path) -> Path:
    path.write_bytes(
        br"{\rtf1\ansi{\fonttbl{\f0 Arial;}}Hello \b mirror\b0\par Unicode \u8212?\par}"
    )
    return path


def _mp4_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", len(payload) + 8, box_type) + payload


def make_mp4(path: Path, *, padding: int = 0) -> Path:
    ftyp = _mp4_box(b"ftyp", b"isom" + struct.pack(">I", 0) + b"isommp42")
    mvhd = bytearray(20)
    struct.pack_into(">I", mvhd, 12, 1_000)
    struct.pack_into(">I", mvhd, 16, 2_500)
    tkhd = bytearray(84)
    struct.pack_into(">I", tkhd, 76, 640 << 16)
    struct.pack_into(">I", tkhd, 80, 360 << 16)
    moov = _mp4_box(b"moov", _mp4_box(b"mvhd", bytes(mvhd)) + _mp4_box(b"trak", _mp4_box(b"tkhd", bytes(tkhd))))
    mdat = _mp4_box(b"mdat", b"\0" * padding)
    path.write_bytes(ftyp + moov + mdat)
    return path


def test_text_metadata_and_decoding(tmp_path: Path) -> None:
    target = tmp_path / "notes.txt"
    target.write_bytes(b"first\r\nsecond\r\n")
    metadata = inspect_target(target, 1024 * 1024)
    document = read_text_document(target, 1024 * 1024)
    assert metadata.kind == "text"
    assert metadata.text_encoding == "utf-8"
    assert metadata.newline_style == "CRLF"
    assert document.text == "first\r\nsecond\r\n"


def test_empty_text_file_is_a_valid_exact_target(tmp_path: Path) -> None:
    target = tmp_path / "empty.txt"
    target.write_bytes(b"")
    metadata = inspect_target(target, 1024 * 1024)
    document = read_text_document(target, 1024 * 1024)
    assert metadata.kind == "text"
    assert metadata.size == 0
    assert document.text == ""


def test_epub_metadata_and_safe_reading(tmp_path: Path) -> None:
    target = make_epub(tmp_path / "book.epub")
    metadata = inspect_target(target, 8 * 1024 * 1024)
    document = read_epub_document(target)
    assert metadata.kind == "ebook"
    assert metadata.ebook_title == "The Twisted Archive"
    assert metadata.ebook_authors == ("Mirror Author",)
    assert metadata.chapter_count == 2
    assert [chapter.title for chapter in document.chapters] == [
        "First reflection",
        "Second reflection",
    ]
    assert "bad()" not in document.chapters[0].text


def test_epub_rejects_unsafe_member_path(tmp_path: Path) -> None:
    target = tmp_path / "unsafe.epub"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("../escape.xhtml", "bad")
        archive.writestr("META-INF/container.xml", "<container/>")
    with pytest.raises(TargetValidationError, match="unsafe member path"):
        inspect_target(target, 8 * 1024 * 1024)


def test_epub_resolves_percent_encoded_spine_href(tmp_path: Path) -> None:
    target = make_epub(tmp_path / "encoded.epub", encoded_spine_href=True)
    document = read_epub_document(target)
    assert document.chapters[0].title == "First reflection"


def test_audio_metadata_reads_wave_properties(tmp_path: Path) -> None:
    target = make_wav(tmp_path / "tone.wav")
    metadata = inspect_target(target, 8 * 1024 * 1024)
    assert metadata.kind == "audio"
    assert metadata.audio_format == "WAVE"
    assert metadata.sample_rate == 8_000
    assert metadata.channels == 1
    assert metadata.duration_ms == 1_000


def test_rtf_is_read_only_and_extracts_safe_text(tmp_path: Path) -> None:
    target = make_rtf(tmp_path / "note.rtf")
    metadata = inspect_target(target, 1024 * 1024)
    document = read_rtf_document(target)
    assert metadata.kind == "rtf"
    assert metadata.document_format == "RTF"
    assert "Arial" not in document.text
    assert "Hello mirror" in document.text
    assert "Unicode —" in document.text


@pytest.mark.parametrize("compressed", [False, True])
def test_fb2_books_use_the_internal_chapter_reader(
    tmp_path: Path, compressed: bool
) -> None:
    suffix = ".fb2.zip" if compressed else ".fb2"
    target = make_fb2(tmp_path / f"book{suffix}", compressed=compressed)
    metadata = inspect_target(target, 8 * 1024 * 1024)
    document = read_fb2_document(target)
    assert metadata.kind == "ebook"
    assert metadata.extension == suffix
    assert metadata.ebook_format == "FB2"
    assert metadata.ebook_title == "Reflected Fiction"
    assert metadata.ebook_authors == ("Mirror Writer",)
    assert [chapter.title for chapter in document.chapters] == [
        "First surface",
        "Second surface",
    ]


def test_pdf_djvu_and_mp4_metadata_validation(tmp_path: Path) -> None:
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.7\n% Twisted Mirror test fixture\n")
    djvu = tmp_path / "scan.djvu"
    djvu.write_bytes(b"AT&TFORM" + struct.pack(">I", 4) + b"DJVM")
    video = make_mp4(tmp_path / "clip.mp4")

    pdf_metadata = inspect_target(pdf, 1024 * 1024)
    djvu_metadata = inspect_target(djvu, 1024 * 1024)
    video_metadata = inspect_target(video, 1024 * 1024)
    assert (pdf_metadata.kind, pdf_metadata.document_format) == ("pdf", "PDF")
    assert (djvu_metadata.kind, djvu_metadata.document_format) == ("djvu", "DjVu")
    assert video_metadata.kind == "video"
    assert video_metadata.duration_ms == 2_500
    assert (video_metadata.width, video_metadata.height) == (640, 360)


def test_new_12_targets_round_trip_through_file_backed_decoder(tmp_path: Path) -> None:
    from PIL import Image

    host = tmp_path / "host.png"
    Image.new("RGB", (40, 30), "navy").save(host)
    targets = [
        make_rtf(tmp_path / "note.rtf"),
        make_fb2(tmp_path / "book.fb2"),
        make_fb2(tmp_path / "packed.fb2.zip", compressed=True),
        tmp_path / "paper.pdf",
        tmp_path / "scan.djvu",
        make_mp4(tmp_path / "clip.mp4", padding=2 * 1024 * 1024),
    ]
    targets[3].write_bytes(b"%PDF-1.7\nfixture\n")
    targets[4].write_bytes(b"AT&TFORM" + struct.pack(">I", 4) + b"DJVU")
    output = tmp_path / "host-twm-6.png"
    embed_images(
        host,
        targets,
        output,
        BuildOptions(profile="private_text", chunk_text_bytes=64 * 1024),
    )
    inspections = inspect_capsules(output, max_payload_bytes=16 * 1024 * 1024)
    assert [item.manifest["target"]["kind"] for item in inspections] == [
        "rtf", "ebook", "ebook", "pdf", "djvu", "video"
    ]
    for index, (inspection, target) in enumerate(
        zip(inspections, targets, strict=True)
    ):
        restored = tmp_path / f"restored-{index}.bin"
        decoded = decode_capsule_to_path(
            output,
            restored,
            capsule_id=inspection.capsule_id,
            max_target_bytes=16 * 1024 * 1024,
        )
        assert decoded.path.read_bytes() == target.read_bytes()


@pytest.mark.parametrize("profile", ["standard_text", "private_text"])
def test_mixed_media_capsules_round_trip_exactly(
    tmp_path: Path, profile: str
) -> None:
    from PIL import Image

    host = tmp_path / "host.png"
    Image.new("RGB", (40, 30), "navy").save(host)
    text = tmp_path / "notes.txt"
    text.write_text("Mirror text — exact.\n", encoding="utf-8")
    audio = make_wav(tmp_path / "tone.wav")
    ebook = make_epub(tmp_path / "book.epub")
    targets = [text, audio, ebook]
    output = tmp_path / "mixed-twm-3.png"

    embed_images(
        host,
        targets,
        output,
        BuildOptions(profile=profile, chunk_text_bytes=64 * 1024),
    )
    inspections = inspect_capsules(output, max_payload_bytes=32 * 1024 * 1024)
    assert [item.manifest["version"] for item in inspections] == [2, 2, 2]
    for inspection, target in zip(inspections, targets, strict=True):
        decoded = decode_capsule(
            output,
            capsule_id=inspection.capsule_id,
            max_target_bytes=32 * 1024 * 1024,
        )
        assert decoded.data == target.read_bytes()
    cleaned = tmp_path / f"cleaned-{profile}.png"
    remove_capsules(
        output,
        cleaned,
        max_target_bytes=32 * 1024 * 1024,
    )
    assert cleaned.read_bytes() == host.read_bytes()


def test_image_capsule_remains_format_v1(tmp_path: Path) -> None:
    from PIL import Image

    host = tmp_path / "host.png"
    target = tmp_path / "target.jpg"
    output = tmp_path / "host-twm.png"
    Image.new("RGB", (40, 30), "navy").save(host)
    Image.new("RGB", (12, 9), "red").save(target)
    embed_images(
        host,
        [target],
        output,
        BuildOptions(profile="standard_text", chunk_text_bytes=64 * 1024),
    )
    inspection = inspect_capsules(output, max_payload_bytes=8 * 1024 * 1024)[0]
    assert inspection.manifest["version"] == 1
    assert decode_capsule(output, max_target_bytes=8 * 1024 * 1024).target.kind == "image"


@pytest.mark.parametrize("profile", ["standard_text", "private_text"])
def test_encrypted_v3_text_capsule_round_trip(
    tmp_path: Path, profile: str
) -> None:
    from PIL import Image

    host = tmp_path / "host.png"
    target = tmp_path / "private-notes.txt"
    output = tmp_path / "host-twm.png"
    Image.new("RGB", (28, 22), "navy").save(host)
    target.write_text("A private reflected document.\n", encoding="utf-8")
    embed_images(
        host,
        [target],
        output,
        BuildOptions(
            profile=profile,
            chunk_text_bytes=64 * 1024,
            password="correct-horse-mirror",
            hide_encrypted_details=True,
        ),
    )
    inspection = inspect_capsules(output, max_payload_bytes=8 * 1024 * 1024)[0]
    assert inspection.manifest["version"] == 3
    assert inspection.manifest["crypto"]["key_mode"] == "password-slot-v1"
    assert inspection.manifest["target"]["details_encrypted"] is True
    with pytest.raises(DecryptionError):
        decode_capsule(
            output,
            password="wrong",
            max_target_bytes=8 * 1024 * 1024,
        )
    decoded = decode_capsule(
        output,
        password="correct-horse-mirror",
        max_target_bytes=8 * 1024 * 1024,
    )
    assert decoded.target.kind == "text"
    assert decoded.data == target.read_bytes()


def test_media_controller_edits_and_saves_a_text_copy(tmp_path: Path) -> None:
    source = tmp_path / "source.txt"
    output = tmp_path / "copy.txt"
    # Keep the fixture byte-identical on Windows and POSIX. Path.write_text()
    # translates LF to the platform newline on Windows, while this test is
    # specifically checking that an LF source remains LF after editing.
    source.write_bytes(b"first line\n")
    controller = MediaController()
    assert controller.openDocument(QUrl.fromLocalFile(str(source)))
    assert controller.kind == "text"
    assert controller.editable
    assert controller.content == "first line\n"
    assert controller.saveDocumentCopy(
        QUrl.fromLocalFile(str(output)), "changed line\n"
    )
    assert output.read_bytes() == b"changed line\n"


def test_media_controller_reads_epub_chapters(tmp_path: Path) -> None:
    source = make_epub(tmp_path / "book.epub")
    controller = MediaController()
    assert controller.openDocument(QUrl.fromLocalFile(str(source)))
    assert controller.kind == "ebook"
    assert not controller.editable
    assert controller.chapterTitles == ["First reflection", "Second reflection"]
    controller.selectChapter(1)
    assert "mirror turns again" in controller.content


def test_media_controller_reads_fb2_and_rtf(tmp_path: Path) -> None:
    controller = MediaController()
    fb2 = make_fb2(tmp_path / "book.fb2")
    assert controller.openDocument(QUrl.fromLocalFile(str(fb2)))
    assert controller.kind == "ebook"
    assert controller.encoding == "FB2"
    assert not controller.editable
    controller.selectChapter(1)
    assert "reflection continues" in controller.content

    rtf = make_rtf(tmp_path / "note.rtf")
    assert controller.openDocument(QUrl.fromLocalFile(str(rtf)))
    assert controller.kind == "rtf"
    assert not controller.editable
    assert "Hello mirror" in controller.content
