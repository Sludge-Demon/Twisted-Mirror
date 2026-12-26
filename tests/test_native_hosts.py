from __future__ import annotations

import base64
import gzip
import hashlib
import lzma
from pathlib import Path
import shutil
import subprocess
import tarfile
import zipfile

from PIL import Image
import pytest
from pypdf import PdfReader, PdfWriter

from twisted_mirror.capsule import decode_capsule_to_path, inspect_capsules
from twisted_mirror.constants import DEFAULT_MAX_TARGET_BYTES, STANDARD_PROFILE
from twisted_mirror.errors import DecryptionError, PasswordRequiredError, TwistedMirrorError
from twisted_mirror.host_formats import scan_host
from twisted_mirror.media_files import inspect_target
from twisted_mirror.models import BuildOptions
from twisted_mirror.native_metadata import NativeMetadataDocument
from twisted_mirror.operations import (
    change_capsule_protection,
    embed_images,
    extract_image,
    remove_capsules,
    remove_selected_capsules,
    suggested_embed_output,
    verify_capsule,
)

LIMIT = DEFAULT_MAX_TARGET_BYTES
OPTIONS = BuildOptions(STANDARD_PROFILE, 512 * 1024, compression="never")
XMP = '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"/></x:xmpmeta>'


def _ffmpeg(*args):
    binary = shutil.which("ffmpeg")
    if not binary:
        pytest.skip("Optional native-media fixture generation needs ffmpeg.")
    subprocess.run(
        [binary, "-hide_banner", "-loglevel", "error", "-nostdin", *map(str, args)],
        check=True,
        capture_output=True,
        timeout=12,
    )


def _host(root: Path, suffix: str) -> Path:
    host = root / f"original.{suffix}"
    if suffix in {"png", "webp", "jpg", "gif"}:
        frame = Image.new("RGB", (32, 24), (12, 34, 56))
        if suffix == "gif":
            frame.save(
                host,
                save_all=True,
                append_images=[Image.new("RGB", frame.size, "red")],
                loop=0,
                duration=100,
                comment=b"original",
            )
        elif suffix == "jpg":
            exif = Image.Exif()
            exif[0x010E] = "Original description with room"
            frame.save(host, progressive=True, exif=exif, comment=b"first")
        else:
            frame.save(host)
    elif suffix == "flac":
        _ffmpeg("-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono", "-t", "0.2", host)
    elif suffix == "mp4":
        _ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=64x48:r=12",
            "-t",
            "1",
            "-c:v",
            "mpeg4",
            "-movflags",
            "+faststart",
            host,
        )
    else:
        writer = PdfWriter()
        writer.add_blank_page(80, 100)
        writer.add_metadata({"/Title": "Original PDF"})
        writer.add_attachment("existing.txt", b"Unaffected")
        with host.open("wb") as stream:
            writer.write(stream)
    return host


@pytest.mark.parametrize("suffix", ["png", "webp", "jpg", "gif", "flac", "mp4", "pdf"])
def test_native_carriers_roundtrip_and_selective_removal(tmp_path, suffix):
    host = _host(tmp_path, suffix)
    first = tmp_path / "résumé.zip"
    with zipfile.ZipFile(first, "w") as archive:
        archive.writestr("folder/hello.txt", "Example text")
    second = tmp_path / "note.txt"
    second.write_text("Exact target", encoding="utf-8")
    third = tmp_path / "third.txt"
    third.write_text("Append", encoding="utf-8")
    embedded = suggested_embed_output(host, count=2)
    result = embed_images(
        host,
        [first, second],
        embedded,
        OPTIONS,
        target_passwords=[None, "known valid test password"],
    )
    assert result.details["host_restores_exactly"]
    a, b = result.details["capsule_ids"]
    extra = tmp_path / f"append.{suffix}"
    embed_images(embedded, [third], extra, OPTIONS, append_existing=True)
    indices = inspect_capsules(extra, max_payload_bytes=LIMIT)
    assert len(indices) == 3
    recovered = tmp_path / "restore.zip"
    extract_image(extra, recovered, password=None, capsule_id=a, max_target_bytes=LIMIT)
    assert recovered.read_bytes() == first.read_bytes()
    verify_capsule(
        extra,
        password="known valid test password",
        capsule_id=b,
        max_target_bytes=LIMIT,
    )
    selected = tmp_path / f"selected.{suffix}"
    remove_selected_capsules(extra, selected, {a}, max_target_bytes=LIMIT)
    assert len(inspect_capsules(selected, max_payload_bytes=LIMIT)) == 2
    clean = tmp_path / f"clean.{suffix}"
    remove_capsules(selected, clean, max_target_bytes=LIMIT)
    assert clean.read_bytes() == host.read_bytes()
    if suffix in {"webp", "jpg", "gif"}:
        with Image.open(host) as old, Image.open(embedded) as new:
            assert (
                old.n_frames == new.n_frames
                if suffix in {"webp", "gif"}
                else old.size == new.size
            )
            for idx in range(getattr(old, "n_frames", 1)):
                old.seek(idx)
                new.seek(idx)
                assert old.convert("RGBA").tobytes() == new.convert("RGBA").tobytes()
    elif suffix in {"flac", "mp4"}:
        _ffmpeg("-i", embedded, "-f", "null", "-")
    elif suffix == "pdf":
        parsed = PdfReader(embedded, strict=True)
        assert parsed.root_object["/Version"] == "/1.5"
        assert parsed.attachments["existing.txt"] == [b"Unaffected"]
        assert len(parsed.pages) == 1


@pytest.mark.parametrize(
    ("suffix", "field", "value"),
    [
        ("webp", "XMP packet", XMP),
        ("jpg", "EXIF · Image description", "Edited"),
        ("jpg", "Comment", "An edited comment"),
        ("gif", "Comment", "GIF note"),
        ("flac", "TITLE", "Lossless audio"),
        ("flac", "CUSTOM_TAG", "A custom value"),
        ("mp4", "Title", "Sample video"),
        ("pdf", "Title", "Document title"),
    ],
)
def test_metadata_carries_through_capsule_removal(tmp_path, suffix, field, value):
    host = _host(tmp_path, suffix)
    target = tmp_path / "target.txt"
    target.write_bytes(b"restore me exactly")
    embedded = tmp_path / f"embedded.{suffix}"
    embed_images(host, [target], embedded, OPTIONS)
    document = NativeMetadataDocument(embedded)
    document.set_field(field, value)
    edited = tmp_path / f"edited.{suffix}"
    document.save(edited)
    report = verify_capsule(edited, password=None, max_target_bytes=LIMIT)
    assert report.details["target"]["name"] == target.name
    clean = tmp_path / f"clean.{suffix}"
    remove_capsules(edited, clean)
    assert NativeMetadataDocument(clean).fields[field] == value
    if suffix == "mp4":
        original_mdat = next(
            box for box in scan_host(host).records if box.type == b"mdat"
        )
        modified_mdat = next(
            box for box in scan_host(edited).records if box.type == b"mdat"
        )
        assert original_mdat.start == modified_mdat.start
        assert (
            host.read_bytes()[original_mdat.start : original_mdat.end]
            == edited.read_bytes()[modified_mdat.start : modified_mdat.end]
        )
        _ffmpeg("-ss", "0.5", "-i", edited, "-f", "null", "-")
    if suffix == "pdf":
        reader = PdfReader(clean)
        assert reader.xmp_metadata.dc_title["x-default"] == value
        assert list(reader.attachments) == ["existing.txt"]
        assert b"TwistedMirror-capsule-" not in clean.read_bytes()


def test_generic_is_opt_in_and_can_change_protection(tmp_path):
    host = _host(tmp_path, "webp")
    source = tmp_path / "project.payload"
    source.write_bytes(b"untouched opaque payload")
    with pytest.raises(TwistedMirrorError, match="Unsupported target type"):
        inspect_target(source, LIMIT)
    from dataclasses import replace

    out = tmp_path / "collection.webp"
    result = embed_images(host, [source], out, replace(OPTIONS, allow_generic=True))
    capsule_id = result.details["capsule_ids"][0]
    decoded = decode_capsule_to_path(
        out, tmp_path / source.name, max_target_bytes=LIMIT, capsule_id=capsule_id
    )
    assert decoded.target.kind == "generic"
    change_capsule_protection(
        out,
        {capsule_id: decoded.path},
        {capsule_id},
        password="known valid test password",
        hide_encrypted_details=True,
        max_target_bytes=LIMIT,
    )
    reopened = decode_capsule_to_path(
        out,
        tmp_path / "recovered.payload",
        max_target_bytes=LIMIT,
        password="known valid test password",
    )
    assert reopened.path.read_bytes() == source.read_bytes()


def test_target_signature_checks(tmp_path):
    empty = tmp_path / "empty.ZIP"
    with zipfile.ZipFile(empty, "w"):
        pass
    assert inspect_target(empty, LIMIT).kind == "archive"
    for suffix in ("docx", "xlsx", "pptx", "odt", "ods", "odp"):
        target = tmp_path / f"document.{suffix}"
        with zipfile.ZipFile(target, "w") as archive:
            if suffix.startswith("od"):
                media = {"odt": "text", "ods": "spreadsheet", "odp": "presentation"}[
                    suffix
                ]
                archive.writestr(
                    "mimetype", f"application/vnd.oasis.opendocument.{media}"
                )
                archive.writestr("content.xml", "fixture")
            else:
                marker = {
                    "docx": "word/document.xml",
                    "xlsx": "xl/workbook.xml",
                    "pptx": "ppt/presentation.xml",
                }[suffix]
                archive.writestr("[Content_Types].xml", "fixture")
                archive.writestr(marker, "fixture")
        assert inspect_target(target, LIMIT).kind == "office"
    tar = tmp_path / "project.tar"
    with tarfile.open(tar, "w"):
        pass
    assert inspect_target(tar, LIMIT).extension == ".tar"
    for suffix, packed in [
        (".tar.gz", gzip.compress(tar.read_bytes())),
        (".tar.xz", lzma.compress(tar.read_bytes())),
    ]:
        target = tmp_path / f"project{suffix}"
        target.write_bytes(packed)
        assert inspect_target(target, LIMIT).extension == suffix
    wrong = tmp_path / "fake.rar"
    wrong.write_text("not an archive", encoding="utf-8")
    with pytest.raises(TwistedMirrorError, match="signature"):
        inspect_target(wrong, LIMIT)


@pytest.mark.parametrize(
    ("filename", "signature"),
    [
        ("legacy.rar", b"Rar!\x1a\x07\x00"),
        ("current.rar", b"Rar!\x1a\x07\x01\x00"),
        ("format.7z", b"7z\xbc\xaf'\x1c"),
        ("bundle.tar.zst", b"\x28\xb5\x2f\xfd"),
        ("movie.mkv", b"\x1a\x45\xdf\xa3\x8b\x42\x82\x88matroska"),
        ("movie.webm", b"\x1a\x45\xdf\xa3\x88\x42\x82\x84webm"),
        ("movie.mov", b"\x00\x00\x00\x14ftypqt  \0\0\0\0qt  "),
        ("picture.avif", b"\x00\x00\x00\x14ftypavif\0\0\0\0avif"),
        ("picture.heic", b"\x00\x00\x00\x14ftypmif1\0\0\0\0heic"),
    ],
)
def test_opaque_signatures_and_bytes(tmp_path, filename, signature):
    """Container recognition is independent of inner archive or decoder validation."""
    host = _host(tmp_path, "webp")
    target = tmp_path / filename
    data = signature + b"\0" * 32
    target.write_bytes(data)
    dest = tmp_path / "twm.webp"
    embed_images(host, [target], dest, OPTIONS)
    decoded = decode_capsule_to_path(
        dest, tmp_path / "recovered.bin", max_target_bytes=LIMIT
    )
    assert decoded.target.name == filename
    assert decoded.path.read_bytes() == data


def test_password_encrypted_zip_preserves_archive_protection(tmp_path):
    # Fixed 152-byte ZipCrypto fixture generated once with Info-ZIP:
    # printf 'test bytes' > word.txt; TZ=UTC touch -t 202001010000 word.txt
    # TZ=UTC zip -q -0 -X -P fixture-password password.zip word.txt
    # The binary fixture is deliberately frozen because ZipCrypto headers contain
    # random bytes. Python's zipfile can read encrypted ZIPs but cannot write them.
    # No zip executable, shell, or third-party ZIP dependency is needed at test time.
    original = base64.b64decode(
        "UEsDBAoACQAAAAAAIVDRWjNAFgAAAAoAAAAIAAAAd29yZC50eHR29apHO2x6+uyWONF/HQtlC/SumW8C"
        "UEsHCNFaM0AWAAAACgAAAFBLAQIeAwoACQAAAAAAIVDRWjNAFgAAAAoAAAAIAAAAAAAAAAAAAACkgQAA"
        "AAB3b3JkLnR4dFBLBQYAAAAAAQABADYAAABMAAAAAAA=",
        validate=True,
    )
    assert hashlib.sha256(original).hexdigest() == (
        "44de38d09ddd85f6b8a16211b0f62fc5e3df45a8a36b77d5f2aa1113b58c6da4"
    )
    target = tmp_path / "password.zip"
    target.write_bytes(original)

    def check_archive(path):
        with zipfile.ZipFile(path) as archive:
            assert archive.namelist() == ["word.txt"]
            member = archive.getinfo("word.txt")
            assert member.flag_bits & 1
            with pytest.raises(RuntimeError, match="password"):
                archive.read(member)
            with pytest.raises(RuntimeError, match="password"):
                archive.read(member, pwd=b"capsule-fixture-password")
            assert archive.read(member, pwd=b"fixture-password") == b"test bytes"

    check_archive(target)
    host = _host(tmp_path, "jpg")
    dest = tmp_path / "twm.jpg"
    embed_images(
        host, [target], dest, OPTIONS, target_passwords=["capsule-fixture-password"]
    )
    inspections = inspect_capsules(dest, max_payload_bytes=LIMIT)
    assert len(inspections) == 1 and inspections[0].encrypted
    assert inspections[0].valid_payload
    recovered = tmp_path / "recovered.zip"
    with pytest.raises(PasswordRequiredError):
        decode_capsule_to_path(dest, recovered, max_target_bytes=LIMIT)
    assert not recovered.exists()
    with pytest.raises(DecryptionError):
        decode_capsule_to_path(
            dest, recovered, password="fixture-password", max_target_bytes=LIMIT
        )
    assert not recovered.exists()
    decoded = decode_capsule_to_path(
        dest,
        recovered,
        password="capsule-fixture-password",
        max_target_bytes=LIMIT,
    )
    assert decoded.target.name == "password.zip"
    assert decoded.target.kind == "archive"
    assert decoded.path.read_bytes() == original
    check_archive(decoded.path)
    restored = tmp_path / "restored.jpg"
    remove_capsules(dest, restored, max_target_bytes=LIMIT)
    assert restored.read_bytes() == host.read_bytes()


def test_native_chunk_corruption_refused(tmp_path):
    host = _host(tmp_path, "webp")
    target = tmp_path / "note.txt"
    target.write_bytes(b"fixture")
    out = tmp_path / "twm.webp"
    embed_images(host, [target], out, OPTIONS)
    part = next(
        record.tm
        for record in scan_host(out).records
        if record.tm and record.tm.type_code == b"tmDc"
    )
    contents = bytearray(out.read_bytes())
    contents[part.data_offset + 3] ^= 1
    out.write_bytes(contents)
    with pytest.raises(TwistedMirrorError, match="checksum"):
        verify_capsule(out, password=None, max_target_bytes=LIMIT)


def test_read_only_and_tampered_host_refuse_writes(tmp_path):
    target = tmp_path / "test.txt"
    target.write_bytes(b"Fixture")
    protected = tmp_path / "protected.pdf"
    writer = PdfWriter()
    writer.add_blank_page(40, 40)
    writer.encrypt("fixture")
    with protected.open("wb") as stream:
        writer.write(stream)
    assert "encrypted" in scan_host(protected).read_only_reason
    with pytest.raises(TwistedMirrorError, match="read-only"):
        embed_images(protected, [target], tmp_path / "refused.pdf", OPTIONS)
    host = _host(tmp_path, "pdf")
    embedded = tmp_path / "packed.pdf"
    embed_images(host, [target], embedded, OPTIONS)
    with embedded.open("ab") as stream:
        stream.write(b"\n% changed after TM\n")
    assert "cannot be traced" in scan_host(embedded).read_only_reason
    with pytest.raises(TwistedMirrorError, match="rewrites are disabled"):
        remove_capsules(embedded, tmp_path / "unsafe.pdf")


def test_webp_transparent_animation_exact_recovery(tmp_path):
    host = tmp_path / "animated.webp"
    first = Image.new("RGBA", (22, 18), (1, 5, 50, 100))
    next_frame = Image.new("RGBA", first.size, (250, 5, 10, 180))
    first.save(
        host,
        save_all=True,
        append_images=[next_frame],
        loop=2,
        duration=[140, 250],
        lossless=True,
    )
    note = tmp_path / "note.txt"
    note.write_text("fixture", encoding="utf-8")
    out = tmp_path / "embedded.webp"
    embed_images(host, [note], out, OPTIONS)
    clean = tmp_path / "clean.webp"
    remove_capsules(out, clean)
    assert clean.read_bytes() == host.read_bytes()
    with Image.open(out) as display:
        assert display.n_frames == 2
        assert display.info["loop"] == 2
        assert display.convert("RGBA").getpixel((0, 0))[3] == 100


@pytest.mark.parametrize("suffix",["png","webp","jpg","gif","flac","mp4","pdf","mkv"])
def test_181_embedded_layout_roundtrip_all_carriers(tmp_path,suffix):
    from twisted_mirror.organization import Organization,sidecar_path
    from twisted_mirror.layout_storage import parse_layout
    from twisted_mirror.capsule import decode_capsule
    if suffix=="mkv":
        host=tmp_path/"base.mkv"
        _ffmpeg("-f","lavfi","-i","testsrc2=s=64x48:r=12","-t","1","-c:v","ffv1",host)
    else:
        host=_host(tmp_path,suffix)
    original=host.read_bytes()
    payload=tmp_path/"secret.txt";payload.write_text("unchanged first")
    other=tmp_path/"other.txt";other.write_text("unchanged second")
    output=tmp_path/f"embed.{suffix}"
    ids=embed_images(host,[payload,other],output,OPTIONS,target_passwords=["secure-password",None]).details["capsule_ids"]
    stats=scan_host(output)
    org=Organization(output,ids,info=stats)
    assert not org.error
    folder=org.create("Unusual confidential folder name 193842")
    org.move(ids,folder)
    org.current=folder;org.set_sort_mode("name")
    assert not sidecar_path(output).exists()
    assert b"Unusual confidential folder name 193842" not in output.read_bytes()
    assert [x.capsule_id for x in inspect_capsules(output,max_payload_bytes=LIMIT)]==ids
    assert decode_capsule(output,password="secure-password",capsule_id=ids[0],max_target_bytes=LIMIT).data==payload.read_bytes()
    # Folder hierarchy travels with just the container file.
    moved=tmp_path/f"moved.{suffix}";output.rename(moved)
    reload=Organization(moved,ids);assert reload.children[folder]==ids and reload.sort_modes[folder]=="name"
    if suffix=="png":
        from twisted_mirror.metadata import MetadataDocument
        doc=MetadataDocument(moved)
    else:
        doc=NativeMetadataDocument(moved)
    # Layout is reserved/protected but never shown as a capsule ID.
    assert not any(row.get("capsuleId")=="@twisted-mirror-layout" for row in doc.rows())
    third=tmp_path/"third.txt";third.write_text("third")
    appended=tmp_path/f"appended.{suffix}"
    new=embed_images(moved,[third],appended,OPTIONS,append_existing=True).details["capsule_ids"][0]
    layout=parse_layout(appended);assert layout["children"][folder]==ids and new in layout["children"][""]
    partial=tmp_path/f"partial.{suffix}"
    remove_selected_capsules(appended,partial,[ids[1]])
    assert parse_layout(partial)["children"][folder]==[ids[0]]
    clean=tmp_path/f"clean.{suffix}"
    remove_selected_capsules(partial,clean,[ids[0],new])
    assert clean.read_bytes()==original and parse_layout(clean) is None


@pytest.mark.parametrize("suffix",["png","mkv","pdf"])
def test_181_layout_survives_protection_and_metadata_save(tmp_path,suffix):
    from twisted_mirror.organization import Organization
    from twisted_mirror.layout_storage import parse_layout
    from twisted_mirror.capsule import decode_capsule
    if suffix=="mkv":
        host=tmp_path/"base.mkv"
        _ffmpeg("-f","lavfi","-i","testsrc2=s=64x48:r=12","-t","1","-c:v","ffv1","-metadata","title=Title",host)
    else:
        host=_host(tmp_path,suffix)
    payload=tmp_path/"payload.txt";payload.write_text("unchanged")
    output=tmp_path/f"embedded.{suffix}";cid=embed_images(host,[payload],output,OPTIONS).details["capsule_ids"][0]
    org=Organization(output,[cid]);folder=org.create("Stored name");org.move([cid],folder)
    before=parse_layout(output)
    change_capsule_protection(output,{cid:payload},[cid],password="new-pass",hide_encrypted_details=True,max_target_bytes=LIMIT)
    assert parse_layout(output)==before
    assert decode_capsule(output,password="new-pass",capsule_id=cid,max_target_bytes=LIMIT).data==payload.read_bytes()
    saved=tmp_path/f"metadata-copy.{suffix}"
    if suffix=="png":
        from twisted_mirror.metadata import MetadataDocument
        doc=MetadataDocument(output)
    else:
        doc=NativeMetadataDocument(output)
        if suffix=="mkv":
            doc.set_field("Segment title","Other")
        else:
            doc.set_field("Title","Changed")
    doc.save(saved)
    assert parse_layout(saved)==before
    assert decode_capsule(saved,password="new-pass",capsule_id=cid,max_target_bytes=LIMIT).data==payload.read_bytes()
