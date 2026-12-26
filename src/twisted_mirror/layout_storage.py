"""Non-capsule HOST layout metadata carried by existing reversible adapters."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import tempfile
import zlib
from dataclasses import replace
from pathlib import Path

from .constants import DEFAULT_MAX_TARGET_BYTES, LAYOUT_KEYWORD, LAYOUT_OWNER
from .errors import TwistedMirrorError
from .host_formats import scan_host, check_writable
from .png_chunks import read_chunk_data, text_chunk_keyword, is_twisted_mirror_chunk, sha256_file

MAX_LAYOUT_BYTES = 8 * 1024 * 1024
# 36 KiB raw -> 48 KiB Base64, below JPEG's APP11 record limit.
PART_BYTES = 36 * 1024
MAX_PACKED_BYTES = MAX_LAYOUT_BYTES + 65536
MAX_PARTS = (MAX_PACKED_BYTES + PART_BYTES - 1) // PART_BYTES
PREFIX = "TM-LAYOUT1"


def raw_layout(path: Path, info=None) -> bytes | None:
    info = info or scan_host(path)
    if getattr(info, "mkv_layout_error", ""):
        raise TwistedMirrorError(info.mkv_layout_error)
    slot_raw = getattr(info, "mkv_layout_raw", None)
    if slot_raw is not None:
        return slot_raw
    return decode_layout_parts(
        read_chunk_data(path, ch, max_bytes=PART_BYTES*2+512)
        for ch in info.chunks
        if ch.type_code == b"iTXt" and text_chunk_keyword(path, ch) == LAYOUT_KEYWORD
    )


def is_layout_wire(raw: bytes) -> bool:
    return raw[4:8] == b"iTXt" and raw[8:].startswith(LAYOUT_KEYWORD.encode("latin-1")+b"\0")


def decode_layout_wire(records) -> bytes | None:
    import struct
    parts=[]
    for wire in records:
        if not is_layout_wire(wire) or len(wire)<12:
            raise TwistedMirrorError("Invalid TARGET layout wire record.")
        size=struct.unpack_from(">I",wire)[0]
        if size!=len(wire)-12 or zlib.crc32(wire[4:-4])!=struct.unpack_from(">I",wire,len(wire)-4)[0]:
            raise TwistedMirrorError("TARGET layout wire checksum failed.")
        parts.append(wire[8:-4])
    return decode_layout_parts(parts)


def decode_layout_parts(records) -> bytes | None:
    from .capsule import decode_itxt
    parts = {}
    digest = None
    count = None
    total = 0
    for data in records:
        try:
            keyword, text, _ = decode_itxt(data,max_text_bytes=PART_BYTES*2+512)
            if keyword != LAYOUT_KEYWORD:
                raise ValueError("invalid keyword")
            token, sha, index, n, encoded = text.split("|", 4)
            index, n = int(index), int(n)
            if token != PREFIX or len(bytes.fromhex(sha)) != 32 or not 1 <= n <= MAX_PARTS or not 0 <= index < n:
                raise ValueError("invalid layout part header")
            if digest is not None and (sha != digest or n != count):
                raise ValueError("conflicting layout metadata")
            if index in parts:
                raise ValueError("duplicate layout part")
            value = base64.b64decode(encoded, validate=True)
            if len(value)>PART_BYTES or (index<n-1 and len(value)!=PART_BYTES):
                raise ValueError("invalid layout part length")
            total += len(value)
            if total>MAX_PACKED_BYTES:
                raise ValueError("layout exceeds size limit")
            parts[index]=value
            digest,count=sha,n
        except (ValueError, TypeError, TwistedMirrorError) as exc:
            raise TwistedMirrorError(f"Invalid embedded TARGET layout: {exc}") from exc
    if not parts:
        return None
    if len(parts)!=count:
        raise TwistedMirrorError("Embedded TARGET layout is incomplete.")
    packed=b"".join(parts[i] for i in range(count))
    try:
        decoder=zlib.decompressobj()
        raw=decoder.decompress(packed,MAX_LAYOUT_BYTES+1)
        if not decoder.eof or decoder.unconsumed_tail or decoder.unused_data or len(raw)>MAX_LAYOUT_BYTES:
            raise ValueError("invalid or oversized compressed layout")
    except (zlib.error,ValueError) as exc:
        raise TwistedMirrorError("Embedded TARGET layout compression check failed.") from exc
    if hashlib.sha256(raw).hexdigest()!=digest:
        raise TwistedMirrorError("Embedded TARGET layout checksum mismatch.")
    return raw


def layout_chunks(raw: bytes):
    from .capsule import encode_itxt
    if not 0<len(raw)<=MAX_LAYOUT_BYTES:
        raise TwistedMirrorError("TARGET layout exceeds the supported size.")
    digest=hashlib.sha256(raw).hexdigest()
    packed=zlib.compress(raw,9)
    count=(len(packed)+PART_BYTES-1)//PART_BYTES
    if len(packed)>MAX_PACKED_BYTES or count>MAX_PARTS:
        raise TwistedMirrorError("TARGET layout exceeds the encoded size limit.")
    for i in range(count):
        data=base64.b64encode(packed[i*PART_BYTES:(i+1)*PART_BYTES]).decode("ascii")
        text=f"{PREFIX}|{digest}|{i}|{count}|{data}"
        yield encode_itxt(LAYOUT_KEYWORD,text,compressed=False)


def host_signature(path: Path):
    s=path.stat()
    return s.st_size,s.st_mtime_ns,s.st_ino,s.st_dev


def _records(path,info):
    """Digest every existing non-layout TM record in wire order, even corrupt IDs."""
    for ch in info.chunks:
        if not is_twisted_mirror_chunk(path,ch):
            continue
        if ch.type_code==b"iTXt" and text_chunk_keyword(path,ch)==LAYOUT_KEYWORD:
            continue
        # Native records already have bounded logical record sizes. PNG may have
        # maliciously enormous chunks; reject unsafe layout writes rather than allocate.
        data=read_chunk_data(path,ch,max_bytes=2*1024*1024+4096)
        yield ch.type_code,hashlib.sha256(data).digest()


def can_fast_save_layout(host: Path, info=None) -> bool:
    """True for an initialized, supported MKV layout carrier (not a size guarantee)."""
    try:
        if info is not None:
            return (getattr(info,"format",None)=="mkv" and
                    not info.read_only_reason and not info.mkv_layout_error and
                    len(info.mkv_layout_slots)==2 and info.mkv_layout_generation < 2**64-1)
        from .host_formats import host_format
        from .matroska import inspect_layout_slots
        if host_format(host)!="mkv":
            return False
        slots,active,generation,raw=inspect_layout_slots(host)
        return bool(slots and generation<2**64-1)
    except (OSError,TwistedMirrorError):
        return False


def _fast_replace(host,raw,expected_signature,max_payload_bytes,current_index,before_replace):
    from .matroska import inspect_layout_slots,_slot_payload,_slot_write,_slot_state,SLOT_HEADER
    from .capsule import build_capsule_index
    slots,active,generation,old_raw=inspect_layout_slots(host)
    if not slots or generation>=2**64-1:
        return None
    packed=_slot_payload(raw)
    if len(packed)+SLOT_HEADER.size>slots[0][1]:
        return None
    # Caller may pass the current index from the same expected host generation.
    # Otherwise validate records before modifying the file, never after commit.
    index=current_index
    info=getattr(index,"png_info",None)
    if (info is None or info.path.resolve()!=host.resolve() or info.size!=expected_signature[0]
            or getattr(info,"mkv_layout_slots",())!=slots
            or info.mkv_layout_generation!=generation or info.mkv_layout_raw!=old_raw):
        index=build_capsule_index(host,max_payload_bytes=max_payload_bytes)
        info=index.png_info
    check_writable(info)
    if (info.mkv_layout_slots!=slots or info.mkv_layout_generation!=generation
            or info.mkv_layout_raw!=old_raw or info.mkv_layout_error):
        raise TwistedMirrorError("Embedded TARGET layout changed; reload HOST.")
    if host_signature(host)!=expected_signature:
        raise TwistedMirrorError("HOST changed during layout storage. No write was made.")
    if raw==old_raw:
        return index
    if before_replace is not None:
        before_replace()
    if host_signature(host)!=expected_signature:
        raise TwistedMirrorError("HOST changed during layout storage. No write was made.")
    with host.open("rb+",buffering=0) as stream:
        s=os.fstat(stream.fileno())
        if (s.st_size,s.st_mtime_ns,s.st_ino,s.st_dev)!=expected_signature:
            raise TwistedMirrorError("HOST changed during layout storage. No write was made.")
        if _slot_state(stream,slots)!=(active,generation,old_raw):
            raise TwistedMirrorError("Embedded TARGET layout changed; reload HOST.")
        inactive=1-active
        _slot_write(stream,slots[inactive],generation+1,packed)
        if _slot_state(stream,slots)!=(inactive,generation+1,raw):
            raise TwistedMirrorError("Embedded TARGET layout slot verification failed.")
        after=os.fstat(stream.fileno())
    # Detect a competing path replacement during the write. A hostile
    # same-stat edit is outside this same-process/user lock's guarantees.
    if host_signature(host)!=(after.st_size,after.st_mtime_ns,after.st_ino,after.st_dev):
        raise TwistedMirrorError("HOST changed during layout storage. Reload HOST.")
    updated=replace(info,mkv_layout_active=inactive,mkv_layout_generation=generation+1,mkv_layout_raw=raw)
    return replace(index,png_info=updated)


def replace_layout(host: Path, raw: bytes, *, expected_signature, max_payload_bytes=DEFAULT_MAX_TARGET_BYTES,
                   before_replace=None,current_index=None,force_full=False):
    """Caller holds .tm-write.lock. Verify both logical records and recovered HOST."""
    from .operations import _write_host, _strip_host, _files_equal
    from .capsule import build_capsule_index
    if host_signature(host)!=expected_signature:
        raise TwistedMirrorError("HOST changed in another session. Reload it before editing.")
    from .host_formats import host_format
    if host_format(host)=="mkv" and not force_full:
        result=_fast_replace(host,raw,expected_signature,max_payload_bytes,current_index,before_replace)
        if result is not None:
            return result
    info=scan_host(host)
    check_writable(info)
    if getattr(info,"mkv_layout_error",""):
        raise TwistedMirrorError(info.mkv_layout_error)
    if shutil.disk_usage(host.parent).free < 5*info.size + 2*len(raw)+1024*1024:
        raise TwistedMirrorError("Not enough disk space for a verified layout rewrite.")
    original_hash=sha256_file(host)
    with tempfile.TemporaryDirectory(prefix=".tm-layout-tmp-",dir=host.parent) as temp:
        temp=Path(temp)
        output=temp/host.name
        base0=temp/"base-original"
        base1=temp/"base-rewritten"
        _write_host(host,output,layout_chunks(raw),remove={LAYOUT_OWNER},info=info)
        rewritten=scan_host(output)
        if raw_layout(output,rewritten)!=raw:
            raise TwistedMirrorError("Embedded layout verification failed.")
        if list(_records(host,info))!=list(_records(output,rewritten)):
            raise TwistedMirrorError("A capsule record changed during layout storage.")
        _strip_host(host,base0,info=info)
        _strip_host(output,base1,info=rewritten)
        if not _files_equal(base0,base1):
            raise TwistedMirrorError("The original HOST would not restore exactly.")
        index=build_capsule_index(output,max_payload_bytes=max_payload_bytes,png_info=rewritten)
        if host_signature(host)!=expected_signature or sha256_file(host)!=original_hash:
            raise TwistedMirrorError("HOST changed during layout storage. No replacement was made.")
        if before_replace is not None:
            before_replace()
        with output.open("rb+") as f:
            os.fsync(f.fileno())
        os.chmod(output,host.stat().st_mode & 0o777)
        os.replace(output,host)
        return replace(index,png_info=replace(index.png_info,path=host))


def parse_layout(path: Path, info=None):
    raw=raw_layout(path,info)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise TwistedMirrorError(f"Malformed embedded TARGET layout: {exc}") from exc
