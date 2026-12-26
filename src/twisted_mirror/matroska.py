"""Reversible native Matroska attachments (RFC 9559 / RFC 8794).

The adapter leaves Cluster, Cues, Tracks, Tags, Chapters and their offsets
unchanged. A bounded first SeekHead (+ following Void) is rewritten; an
existing Attachments element is voided in place and its AttachedFile children
are copied byte-for-byte into one indexed, appended Attachments element.
A private receipt records only the old bytes of those patches and original
length/hash. Removal reconstructs and validates the original before rewriting.
Layouts outside these invariants fail closed rather than remuxing the host.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import tempfile
import uuid
import zlib
from dataclasses import dataclass
from pathlib import Path

from .errors import IntegrityError
from .host_formats import (
    BLOCK, MAX_RECORDS, MAX_RECORD, WRAPPER, HostInfo, NativeRecord,
    _logical, copy_range, read_at, logical_wire,
)

EBML = 0x1A45DFA3
SEGMENT = 0x18538067
SEEKHEAD = 0x114D9B74
SEEK = 0x4DBB
SEEKID = 0x53AB
SEEKPOS = 0x53AC
INFO = 0x1549A966
TRACKS = 0x1654AE6B
CLUSTER = 0x1F43B675
CUES = 0x1C53BB6B
ATTACH = 0x1941A469
CHAPTERS = 0x1043A770
TAGS = 0x1254C367
ATTACHED = 0x61A7
FILE_NAME = 0x466E
FILE_DATA = 0x465C
FILE_MIME = 0x4660
FILE_UID = 0x46AE
CRC = 0xBF
VOID = 0xEC
RECEIPT = b"TwistedMirror-MKV-receipt\x00\x01"
PREFIX = "TwistedMirror-"
RECEIPT_NAME = "TwistedMirror-recovery-v1.bin"
# Only FileData bytes in these reserved, private attachments are ever patched.
# Fixed guards isolate mutable pages from the EBML header and adjacent slots.
SLOT_NAMES = ("TwistedMirror-layout-a-v2.bin", "TwistedMirror-layout-b-v2.bin")
SLOT_MAGIC = b"TMlayout-slot-v2"
SLOT_HEADER = struct.Struct(">16sQI32s")
SLOT_PAGE = 4096
SLOT_GUARDS = 3*SLOT_PAGE
SLOT_MIN = 64*1024
SLOT_MAX = 16*1024*1024
MAX_PATCH = 1024 * 1024
MAX_RECEIPT = 2 * MAX_PATCH
NAMES = {
    EBML: b"EBML", SEGMENT: b"Segment", SEEKHEAD: b"SeekHead", INFO: b"Info",
    TRACKS: b"Tracks", CLUSTER: b"Cluster", CUES: b"Cues", ATTACH: b"Attachments",
    CHAPTERS: b"Chapters", TAGS: b"Tags", VOID: b"Void", CRC: b"CRC-32",
}


@dataclass(frozen=True)
class Element:
    id: int
    start: int
    data: int
    end: int
    size_pos: int
    size_width: int
    unknown: bool = False


def fail(reason):
    return IntegrityError("Matroska: " + reason)


def _vint(stream, pos, *, ident=False):
    first = read_at(stream, pos, 1)[0]
    if not first:
        raise fail("invalid zero EBML VINT.")
    width = 9-first.bit_length()
    if width > (4 if ident else 8):
        raise fail("unsupported EBML VINT width.")
    value = int.from_bytes(read_at(stream, pos, width), "big")
    if not ident:
        value ^= 1 << (7*width)
    return value, width


def element(stream, start, stop):
    ident, n = _vint(stream, start, ident=True)
    size, m = _vint(stream, start+n)
    data = start+n+m
    unknown = size == (1 << (7*m))-1
    end = stop if unknown else data+size
    if data > end or end > stop:
        raise fail("element exceeds its parent.")
    return Element(ident, start, data, end, start+n, m, unknown)


def children(stream, start, stop, *, allow_unknown=False):
    count = 0
    while start < stop:
        item = element(stream, start, stop)
        if item.unknown and not allow_unknown:
            raise fail("unknown-length nested element; writing is unsupported.")
        yield item
        start = item.end
        count += 1
        if count > MAX_RECORDS:
            raise fail("too many EBML elements.")


def ident_bytes(value):
    return value.to_bytes((value.bit_length()+7)//8, "big")


def size_bytes(value, width=None):
    if width is None:
        width = next((w for w in range(1,9) if value < (1 << (7*w))-1), 0)
    if not 1 <= width <= 8 or not 0 <= value < (1 << (7*width))-1:
        raise fail("new size does not fit the existing EBML size field.")
    return ((1 << (7*width)) | value).to_bytes(width, "big")


def box(kind, data, width=None):
    return ident_bytes(kind)+size_bytes(len(data), width)+data


def void_header(total):
    for w in range(1,9):
        if 0 <= total-1-w < (1 << (7*w))-1:
            return b"\xec"+size_bytes(total-1-w,w)
    raise fail("not enough space for a legal Void.")


def uint(value):
    return value.to_bytes(max(1,(value.bit_length()+7)//8),"big")


def _layout(stream, size):
    header = element(stream, 0, size)
    if header.id != EBML or header.unknown:
        raise fail("invalid EBML header.")
    doc = [x for x in children(stream,header.data,header.end) if x.id==0x4282]
    if len(doc)!=1 or read_at(stream,doc[0].data,doc[0].end-doc[0].data)!=b"matroska":
        raise fail("only Matroska DocType is supported as HOST (not WebM).")
    segment = element(stream,header.end,size)
    if segment.id!=SEGMENT or segment.end!=size:
        raise fail("only a single complete Segment is supported.")
    top = list(children(stream, segment.data, segment.end, allow_unknown=True))
    reason = ""
    if any(x.unknown for x in top):
        reason = "Unknown-length Segment children are inspect-only."
    if sum(x.id==SEEKHEAD for x in top)!=1 or not top or top[0].id!=SEEKHEAD:
        reason = "A single leading SeekHead is required for safe Matroska rewriting."
    if any(x.id==CRC for x in top):
        reason = "Segment-level CRC is inspect-only."
    if sum(x.id==ATTACH for x in top)>1:
        reason = "Multiple Attachments elements are inspect-only."
    if any(x.id not in NAMES for x in top):
        reason = "Unrecognized top-level Matroska elements are inspect-only."
    if not all(any(x.id==kind for x in top) for kind in (INFO, TRACKS, CLUSTER)):
        raise fail("missing Info, Tracks or Cluster.")
    return header,segment,top,reason


def _attachment_fields(stream, node):
    values = {}
    for item in children(stream,node.data,node.end):
        if item.id in (FILE_NAME, FILE_DATA, FILE_MIME, FILE_UID):
            if item.id in values:
                raise fail("duplicate attachment field.")
            values[item.id]=item
    if set(values)!={FILE_NAME, FILE_DATA, FILE_MIME, FILE_UID}:
        raise fail("missing attachment fields.")
    name = values[FILE_NAME]
    uid = values[FILE_UID]
    if name.end-name.data>4096 or not 1<=uid.end-uid.data<=8:
        raise fail("oversized attachment filename or invalid UID.")
    return (read_at(stream,name.data,name.end-name.data).decode("utf-8","replace"),
            int.from_bytes(read_at(stream,uid.data,uid.end-uid.data),"big"),
            values[FILE_DATA])


def _attachments(stream, top):
    items=[]
    for parent in top:
        if parent.id==ATTACH and not parent.unknown:
            for node in children(stream,parent.data,parent.end):
                if node.id==ATTACHED:
                    name,uid,data=_attachment_fields(stream,node)
                    items.append((name,uid,data,node,parent))
                    if len(items)>MAX_RECORDS:
                        raise fail("too many attachment records.")
                elif node.id not in (CRC,VOID):
                    raise fail("unexpected child in Attachments.")
    if len({x[1] for x in items})!=len(items) or any(x[1]==0 for x in items):
        raise fail("duplicate or zero attachment UIDs.")
    return items


def _seek_patch(stream, segment, top, new_position):
    seek=top[0]
    if seek.id!=SEEKHEAD:
        raise fail("leading SeekHead required.")
    region_end=top[1].end if len(top)>1 and top[1].id==VOID and top[1].end-seek.start<=MAX_PATCH else seek.end
    if region_end-seek.start>MAX_PATCH:
        raise fail("SeekHead exceeds safe patch limit.")
    original=[]
    has_crc=False
    seen=set()
    for part in children(stream,seek.data,seek.end):
        if part.id==CRC:
            if has_crc or part!=element(stream,seek.data,seek.end) or part.end-part.data!=4:
                raise fail("unsupported SeekHead CRC layout.")
            raw=read_at(stream,part.end,seek.end-part.end)
            if int.from_bytes(read_at(stream,part.data,4),"little") != zlib.crc32(raw):
                raise fail("SeekHead CRC mismatch.")
            has_crc=True
        elif part.id==VOID:
            continue
        elif part.id==SEEK:
            fields=list(children(stream,part.data,part.end))
            if len(fields)!=2 or {x.id for x in fields}!={SEEKID,SEEKPOS}:
                raise fail("unsupported Seek entry layout.")
            a=next(x for x in fields if x.id==SEEKID)
            b=next(x for x in fields if x.id==SEEKPOS)
            if not 1<=a.end-a.data<=4 or not 1<=b.end-b.data<=8:
                raise fail("invalid seek field length.")
            target=int.from_bytes(read_at(stream,a.data,a.end-a.data),"big")
            pos=int.from_bytes(read_at(stream,b.data,b.end-b.data),"big")+segment.data
            if (target,pos) in seen or not any(x.id==target and x.start==pos for x in top):
                raise fail("Seek entry does not address an actual Segment child.")
            seen.add((target,pos))
            if target!=ATTACH:
                original.append(read_at(stream,part.start,part.end-part.start))
        else:
            raise fail("unexpected SeekHead child.")
    # Existing entries stay unchanged. Add one explicit index to the sole active Attachments.
    original.append(box(SEEK,box(SEEKID,ident_bytes(ATTACH))+box(SEEKPOS,uint(new_position-segment.data))))
    payload=b"".join(original)
    if has_crc:
        payload=box(CRC,zlib.crc32(payload).to_bytes(4,"little"))+payload
    capacity=region_end-seek.start
    for width in range(1,9):
        try:
            head=box(SEEKHEAD,payload,width)
        except IntegrityError:
            continue
        rest=capacity-len(head)
        if rest<0 or rest==1:
            continue
        if rest:
            vh=void_header(rest)
            head+=vh+b"\0"*(rest-len(vh))
        return seek.start,head
    raise fail("SeekHead lacks sufficient existing padding for the new attachment index.")


def _read_receipt(stream,data,active,segment):
    length=data.end-data.data
    if length>MAX_RECEIPT:
        raise fail("recovery receipt exceeds size limit.")
    raw=read_at(stream,data.data,length)
    if not raw.startswith(RECEIPT):
        raise fail("unrecognized recovery receipt.")
    try:
        value=json.loads(raw[len(RECEIPT):])
        size=value["size"]
        digest=value["sha256"]
        if type(size)!=int or size!=active.start or active.end!=segment.end or size<=segment.data:
            raise ValueError("receipt length does not match appended Attachments")
        if not isinstance(digest,str) or len(bytes.fromhex(digest))!=32:
            raise ValueError("invalid digest")
        patches=[]
        for pos,encoded in value["patches"]:
            old=base64.b64decode(encoded,validate=True)
            if type(pos)!=int or not segment.size_pos<=pos<size or not old or len(old)>MAX_PATCH or pos+len(old)>size:
                raise ValueError("invalid restoration patch")
            patches.append((pos,old))
        if not 1<=len(patches)<=3 or sum(len(x[1]) for x in patches)>MAX_PATCH+32:
            raise ValueError("invalid patch count/size")
        patches.sort()
        if any(a+len(b)>c for (a,b),(c,d) in zip(patches,patches[1:])):
            raise ValueError("overlapping restoration patches")
        return size,digest,patches
    except (ValueError,TypeError,KeyError,OverflowError) as exc:
        raise fail("invalid recovery receipt: "+str(exc)) from exc


def _inspect(path):
    size=path.stat().st_size
    with path.open("rb") as stream:
        header,segment,top,reason=_layout(stream,size)
        items=_attachments(stream,top)
        receipts=[]
        tm=[]
        has_slots=False
        for name,uid,data,node,parent in items:
            if name==RECEIPT_NAME and data.end-data.data>=len(RECEIPT) and read_at(stream,data.data,len(RECEIPT))==RECEIPT:
                receipts.append(_read_receipt(stream,data,parent,segment))
            elif name in SLOT_NAMES:
                has_slots=True
            elif name.startswith(PREFIX) and data.end-data.data>=len(WRAPPER) and read_at(stream,data.data,len(WRAPPER))==WRAPPER:
                tm.append((name,uid,data,node,parent))
        if len(receipts)>1 or bool(tm or has_slots)!=bool(receipts):
            raise fail("capsule attachments lack a unique recovery receipt.")
        if receipts and not reason:
            # An indexed capsule host must keep its single active Attachments entry.
            try:
                _seek_patch(stream,segment,top,receipts[0][0])
                seek=top[0]
                entries=[x for x in children(stream,seek.data,seek.end) if x.id==SEEK]
                positions=[]
                for ent in entries:
                    parts={x.id:x for x in children(stream,ent.data,ent.end)}
                    if SEEKID in parts and int.from_bytes(read_at(stream,parts[SEEKID].data,parts[SEEKID].end-parts[SEEKID].data),"big")==ATTACH:
                        p=parts[SEEKPOS];positions.append(int.from_bytes(read_at(stream,p.data,p.end-p.data),"big")+segment.data)
                if positions!=[receipts[0][0]]:
                    raise fail("recovery attachments are not uniquely indexed.")
            except IntegrityError as exc:
                reason=str(exc)
        if not receipts and not reason:
            try:
                _seek_patch(stream,segment,top,size)
                if not segment.unknown:
                    # At least one additional byte must fit; full size checked on write.
                    size_bytes(segment.end-segment.data+1,segment.size_width)
            except IntegrityError as exc:
                reason=str(exc)
        return header,segment,top,items,tm,receipts[0] if receipts else None,reason


def _slot_geometry(stream, items, receipt):
    """Recognize slots by immutable attachment names, not mutable contents."""
    reserved=[x for x in items if x[0] in SLOT_NAMES]
    if not reserved:
        return ()
    if len(reserved)!=2 or {x[0] for x in reserved}!=set(SLOT_NAMES) or not receipt:
        raise fail("missing or duplicate internal layout slots.")
    slots=[]
    for name in SLOT_NAMES:
        _,uid,data,node,parent=next(x for x in reserved if x[0]==name)
        if parent.start!=receipt[0] or parent.unknown or node.unknown or data.unknown:
            raise fail("invalid internal layout slot carrier.")
        # No outer CRC may cover mutable FileData bytes. Writer creates exact
        # fields only; reject edited/foreign structures rather than patch them.
        if any(c.id==CRC for c in children(stream,parent.data,parent.end)):
            raise fail("internal layout slot parent has a CRC.")
        fields=list(children(stream,node.data,node.end))
        if {c.id for c in fields}!={FILE_NAME,FILE_MIME,FILE_UID,FILE_DATA} or len(fields)!=4:
            raise fail("unexpected internal layout slot fields.")
        mime=next(c for c in fields if c.id==FILE_MIME)
        if mime.end-mime.data!=24 or read_at(stream,mime.data,24)!=b"application/octet-stream":
            raise fail("unexpected internal layout slot MIME.")
        capacity=data.end-data.data-SLOT_GUARDS
        if not SLOT_MIN<=capacity<=SLOT_MAX or capacity & (capacity-1):
            raise fail("invalid internal layout slot capacity.")
        pos=((data.data+SLOT_PAGE+SLOT_PAGE-1)//SLOT_PAGE)*SLOT_PAGE
        if pos+capacity>data.end-SLOT_PAGE:
            raise fail("internal layout slot has insufficient guard space.")
        slots.append((pos,capacity))
    if slots[0][1]!=slots[1][1]:
        raise fail("internal layout slot capacities differ.")
    return tuple(slots)


def _slot_payload(raw):
    from .layout_storage import MAX_LAYOUT_BYTES, MAX_PACKED_BYTES
    if not 0<len(raw)<=MAX_LAYOUT_BYTES:
        raise fail("TARGET layout exceeds the supported size.")
    packed=zlib.compress(raw,9)
    if len(packed)>MAX_PACKED_BYTES:
        raise fail("TARGET layout exceeds the encoded size limit.")
    return packed


def _slot_capacity(packed):
    size=max(SLOT_MIN,1<<(SLOT_HEADER.size+len(packed)-1).bit_length())
    if size>SLOT_MAX:
        raise fail("TARGET layout exceeds the slot capacity limit.")
    return size


def _slot_read(stream, slot):
    from .layout_storage import MAX_LAYOUT_BYTES, MAX_PACKED_BYTES
    pos,cap=slot
    magic,gen,n,digest=SLOT_HEADER.unpack(read_at(stream,pos,SLOT_HEADER.size))
    if magic!=SLOT_MAGIC or not gen or not 1<=n<=min(cap-SLOT_HEADER.size,MAX_PACKED_BYTES):
        return None
    packed=read_at(stream,pos+SLOT_HEADER.size,n)
    if hashlib.sha256(struct.pack(">QI",gen,n)+packed).digest()!=digest:
        return None
    try:
        decoder=zlib.decompressobj()
        raw=decoder.decompress(packed,MAX_LAYOUT_BYTES+1)
        if not decoder.eof or decoder.unconsumed_tail or decoder.unused_data or not 0<len(raw)<=MAX_LAYOUT_BYTES:
            return None
    except zlib.error:
        return None
    return gen,raw


def _slot_state(stream, slots):
    valid=[(i,value) for i,slot in enumerate(slots) if (value:=_slot_read(stream,slot)) is not None]
    if not valid:
        raise fail("both embedded TARGET layout slots are invalid.")
    if len(valid)==2 and valid[0][1][0]==valid[1][1][0] and valid[0][1][1]!=valid[1][1][1]:
        raise fail("conflicting embedded TARGET layout generations.")
    active,(generation,raw)=max(valid,key=lambda item:item[1][0])
    return active,generation,raw


def _slot_write(stream, slot, generation, packed):
    """Commit inactive slot body first; the durable previous generation is untouched."""
    pos,cap=slot
    if not 0<generation<2**64 or len(packed)+SLOT_HEADER.size>cap:
        raise fail("TARGET layout does not fit its reserved slot.")
    # Write only the bounded writable region, not guards or container headers.
    stream.seek(pos+SLOT_HEADER.size)
    payload=packed+b"\0"*(cap-SLOT_HEADER.size-len(packed))
    if stream.write(payload)!=len(payload):
        raise fail("short layout slot body write.")
    stream.flush(); os.fsync(stream.fileno())
    header=SLOT_HEADER.pack(SLOT_MAGIC,generation,len(packed),
                            hashlib.sha256(struct.pack(">QI",generation,len(packed))+packed).digest())
    stream.seek(pos)
    if stream.write(header)!=len(header):
        raise fail("short layout slot header write.")
    stream.flush(); os.fsync(stream.fileno())


def inspect_layout_slots(path):
    """Read Matroska structure and bounded layouts without reading capsule data."""
    _,_,_,items,tm,receipt,reason=_inspect(path)
    with path.open("rb") as stream:
        slots=_slot_geometry(stream,items,receipt)
        if not slots:
            return (),-1,0,None
        if reason:
            raise fail(reason)
        # Disallow a competing legacy layout alongside the new slots. Inspect
        # only logical type and keyword prefixes, not large capsule payloads.
        from .constants import LAYOUT_KEYWORD
        for _,_,data,*_ in tm:
            prefix=read_at(stream,data.data,min(data.end-data.data,len(WRAPPER)+8+len(LAYOUT_KEYWORD)+1))
            if prefix[len(WRAPPER)+4:len(WRAPPER)+8]==b"iTXt" and prefix[len(WRAPPER)+8:].startswith(LAYOUT_KEYWORD.encode("latin-1")+b"\0"):
                raise fail("conflicting legacy and dual-slot TARGET layout.")
        return (slots,*_slot_state(stream,slots))


def scan_matroska(path, context=None):
    header,segment,top,items,tm,receipt,reason=_inspect(path)
    records=[NativeRecord(NAMES[header.id],header.start,header.end,header.data,header.end)]
    records.extend(NativeRecord(NAMES.get(x.id,ident_bytes(x.id)),x.start,x.end,x.data,x.end) for x in top)
    chunks=[]
    tm_ids={x[1] for x in tm}
    with path.open("rb") as stream:
        for name,uid,data,node,parent in items:
            rec=NativeRecord(b"AttachedFile",node.start,node.end,data.data,data.end)
            if name in SLOT_NAMES:
                rec=NativeRecord(b"TMLayout",node.start,node.end,data.data,data.end)
            elif uid in tm_ids:
                chunk=_logical(stream,len(records),rec)
                chunks.append(chunk)
                rec=NativeRecord(rec.type,rec.start,rec.end,rec.data,rec.stop,chunk)
            records.append(rec)
    if context is not None:
        context.report("inspect",segment.end,segment.end,"Inspected Matroska structure","blue")
    slots=()
    active=-1
    generation=0
    raw=None
    error=""
    if any(x[0] in SLOT_NAMES for x in items):
        try:
            slots,active,generation,raw=inspect_layout_slots(path)
        except IntegrityError as exc:
            error=str(exc)
    return HostInfo(path,segment.end,"mkv",tuple(records),tuple(chunks),read_only_reason=reason,
                    mkv_layout_slots=slots,mkv_layout_active=active,mkv_layout_generation=generation,
                    mkv_layout_raw=raw,mkv_layout_error=error)


def _restore_base(path, output, receipt):
    size,digest,patches=receipt
    h=hashlib.sha256()
    with path.open("rb") as source,output.open("wb") as dest:
        pos=0
        def copy_hash(end):
            nonlocal pos
            source.seek(pos)
            while pos<end:
                data=read_at(source,pos,min(BLOCK,end-pos))
                dest.write(data); h.update(data); pos+=len(data)
        for offset,old in patches:
            copy_hash(offset)
            dest.write(old); h.update(old); pos=offset+len(old)
        copy_hash(size)
    if h.hexdigest()!=digest:
        raise fail("the original-host recovery checksum does not match; the HOST was changed.")
    # Validate that restoration produces a supported *original* container,
    # never recursively trust an arbitrary embedded receipt.
    if _inspect(output)[5] is not None:
        raise fail("nested recovery receipt in restored source.")


def _attachment(name,data,uid):
    return box(ATTACHED,box(FILE_NAME,name.encode("utf-8"))+box(FILE_MIME,b"application/octet-stream")+
               box(FILE_UID,uint(uid))+box(FILE_DATA,data))


def write_matroska(info,output,additions,skip,*,preserve_layout=True,layout_raw=None):
    from .layout_storage import raw_layout, is_layout_wire, decode_layout_wire
    if preserve_layout and layout_raw is None:
        layout_raw=raw_layout(info.path,info)
    pending_layout=[]
    with tempfile.TemporaryDirectory(prefix=".tm-mkv-",dir=output.parent) as tmp:
        tmp=Path(tmp)
        base=info.path
        *_,receipt,reason=_inspect(base)
        if reason:
            raise fail(reason)
        if receipt:
            base=tmp/"original.mkv"
            _restore_base(info.path,base,receipt)
        # Spool added/retained capsules without holding a video or full payload in RAM.
        spool=tmp/"attachments.bin"
        header,segment,top,items,tm,old_receipt,reason=_inspect(base)
        if old_receipt or reason:
            raise fail(reason or "unexpected recovery receipt in base.")
        uids={x[1] for x in items}
        names={x[0] for x in items}
        def uid():
            while True:
                n=int.from_bytes(os.urandom(8),"big")
                if n and n not in uids:
                    uids.add(n)
                    return n
        count=0
        slot_packed=None
        with spool.open("wb") as out:
            # Preserve even unusual existing metadata on AttachedFile via exact copy.
            with base.open("rb") as source:
                for name,_,data,node,parent in items:
                    copy_range(source,out,node.start,node.end)
            def add(raw,*,incoming=False):
                nonlocal count
                if is_layout_wire(raw):
                    if incoming:
                        pending_layout.append(raw)
                    return
                count+=1
                if count+len(items)>MAX_RECORDS or len(raw)>MAX_RECORD+12:
                    raise fail("capsule carrier limit exceeded.")
                name=PREFIX+uuid.uuid4().hex+".bin"
                while name in names:
                    name=PREFIX+uuid.uuid4().hex+".bin"
                out.write(_attachment(name,WRAPPER+raw,uid()))
            for rec in info.records:
                if rec.tm and rec.start not in skip:
                    add(logical_wire(info.path,rec))
            for raw in additions:
                add(raw,incoming=True)
            if pending_layout:
                layout_raw=decode_layout_wire(pending_layout)
            if layout_raw is not None:
                slot_packed=_slot_payload(layout_raw)
                capacity=_slot_capacity(slot_packed)
                if count+len(items)+2>MAX_RECORDS or any(n in names for n in SLOT_NAMES):
                    raise fail("reserved layout names conflict or attachment count limit exceeded.")
                for name in SLOT_NAMES:
                    out.write(_attachment(name,b"\0"*(capacity+SLOT_GUARDS),uid()))
                count+=2
        if not count:
            with base.open("rb") as source,output.open("wb") as dest:
                copy_range(source,dest,0,base.stat().st_size)
            return
        base_size=base.stat().st_size
        with base.open("rb") as source:
            patches=[_seek_patch(source,segment,top,base_size)]
            old=next((x for x in top if x.id==ATTACH),None)
            if old:
                patches.append((old.start,void_header(old.end-old.start)))
            # The receipt size depends on old bytes, not the new Segment length.
            if not segment.unknown:
                patches.append((segment.size_pos,b"\0"*segment.size_width))
            patches.sort()
            original=[(pos,base64.b64encode(read_at(source,pos,len(new))).decode("ascii")) for pos,new in patches]
            h=hashlib.sha256()
            source.seek(0)
            while block:=source.read(BLOCK):
                h.update(block)
            recovery=RECEIPT+json.dumps({"size":base_size,"sha256":h.hexdigest(),"patches":original},
                                       separators=(",",":")).encode()
            if len(recovery)>MAX_RECEIPT:
                raise fail("recovery receipt exceeds safe size limit.")
            if RECEIPT_NAME in names:
                raise fail("reserved receipt filename already exists.")
            receipt_file=_attachment(RECEIPT_NAME,recovery,uid())
            payload=spool.stat().st_size+len(receipt_file)
            attachment_header=ident_bytes(ATTACH)+size_bytes(payload)
            final_size=base_size+len(attachment_header)+payload
            if not segment.unknown:
                patches=[(pos,size_bytes(final_size-segment.data,segment.size_width) if pos==segment.size_pos else data)
                         for pos,data in patches]
            with output.open("wb") as dest:
                pos=0
                for offset,data in patches:
                    copy_range(source,dest,pos,offset)
                    dest.write(data);pos=offset+len(data)
                copy_range(source,dest,pos,base_size)
                dest.write(attachment_header)
                with spool.open("rb") as attached:
                    copy_range(attached,dest,0,spool.stat().st_size)
                dest.write(receipt_file)
    if slot_packed is not None:
        _,_,_,items,_,receipt,reason=_inspect(output)
        if reason or not receipt:
            raise fail("new layout slot carrier failed validation.")
        with output.open("rb+") as stream:
            slots=_slot_geometry(stream,items,receipt)
            for i,slot in enumerate(slots):
                _slot_write(stream,slot,i+1,slot_packed)
            if _slot_state(stream,slots)[2]!=layout_raw:
                raise fail("new layout slot verification failed.")
    # Verify the active SeekHead actually addresses the new attachment list.
    _,seg,top,_,_,receipt,reason=_inspect(output)
    if not receipt or reason:
        raise fail("written recovery/seek structure could not be verified.")
    with output.open("rb") as stream:
        # Validates every seek entry including the new Attachment position.
        _seek_patch(stream,seg,top,receipt[0])


def _metadata_entries(path):
    """Field labels, text, and exact-length-safe locations with CRC ancestors."""
    fields, locations = {}, {}
    _,_,top,items,tm,receipt,reason=_inspect(path)
    def field(stream,key,element,parents,editable):
        if element.end-element.data>4096:
            return
        raw=read_at(stream,element.data,element.end-element.data)
        fields[key]=raw.decode("utf-8","replace")
        if editable and not reason and raw.decode("utf-8","replace").encode("utf-8")==raw:
            try:
                for parent in parents:
                    _metadata_crc(stream,parent,verify=True)
            except IntegrityError:
                return
            locations[key]=(element,parents)
    with path.open("rb") as stream:
        for item in top:
            if item.id==INFO and not item.unknown:
                for x in children(stream,item.data,item.end):
                    label={0x7BA9:"Segment title",0x4D80:"Muxing application",0x5741:"Writing application"}.get(x.id)
                    if label:
                        field(stream,label,x,[item],x.id==0x7BA9)
            elif item.id==TAGS and not item.unknown:
                for tag in children(stream,item.data,item.end):
                    if tag.id!=0x7373:
                        continue
                    for sub in children(stream,tag.data,tag.end):
                        if sub.id!=0x67C8:
                            continue
                        parts={x.id:x for x in children(stream,sub.data,sub.end)}
                        n,v=parts.get(0x45A3),parts.get(0x4487)
                        if n and v and n.end-n.data<=256:
                            name=read_at(stream,n.data,n.end-n.data).decode("utf-8","replace")
                            field(stream,f"Tag · {name} [{sub.start}]",v,[sub,tag,item],True)
    tm_ids={x[1] for x in tm}
    for name,uid,data,node,parent in items:
        if uid not in tm_ids and name!=RECEIPT_NAME and name not in SLOT_NAMES:
            fields[f"Attachment · {name} [{uid}]"]=f"{data.end-data.data:,} bytes"
    return fields,locations


def _metadata_crc(stream,parent,*,verify=False):
    if parent.end-parent.data>8*MAX_PATCH:
        raise fail("metadata parent exceeds edit limit.")
    crc=[x for x in children(stream,parent.data,parent.end) if x.id==CRC]
    if not crc:
        return
    if len(crc)!=1 or crc[0].start!=parent.data or crc[0].end-crc[0].data!=4:
        raise fail("unsupported metadata CRC layout.")
    part=crc[0]
    value=zlib.crc32(read_at(stream,part.end,parent.end-part.end)).to_bytes(4,"little")
    if verify:
        if value!=read_at(stream,part.data,4):
            raise fail("metadata CRC mismatch.")
    else:
        stream.seek(part.data)
        stream.write(value)


def inspect_fields(path):
    fields,locations=_metadata_entries(path)
    return fields,{key: element.end-element.data for key,(element,parents) in locations.items()}


def edit_metadata(info,output,edits):
    """Exact-width existing UTF-8 field edits; no offset/size changes."""
    with tempfile.TemporaryDirectory(prefix=".tm-mkv-meta-",dir=output.parent) as tmp:
        base=Path(tmp)/"original.mkv"
        *_,receipt,reason=_inspect(info.path)
        if reason:
            raise fail(reason)
        if receipt:
            _restore_base(info.path,base,receipt)
        else:
            with info.path.open("rb") as source,base.open("wb") as dest:
                copy_range(source,dest,0,info.size)
        _,locations=_metadata_entries(base)
        ancestors=set()
        with base.open("rb+") as stream:
            for key,value in edits.items():
                if key not in locations:
                    raise fail("field is not safely editable.")
                node,parents=locations[key]
                raw=value.encode("utf-8")
                if len(raw)!=node.end-node.data:
                    raise fail("metadata edit must retain its UTF-8 byte length.")
                stream.seek(node.data);stream.write(raw)
                ancestors.update(parents)
            # Deepest CRC first, then its parents.
            for parent in sorted(ancestors,key=lambda x:x.end-x.start):
                _metadata_crc(stream,parent)
        if receipt:
            from .host_formats import scan_host
            from .layout_storage import raw_layout
            write_matroska(scan_host(base),output,(logical_wire(info.path,rec) for rec in info.records if rec.tm),set(),
                           layout_raw=raw_layout(info.path,info))
            # Metadata has a new intended base; verify exact reconstruction.
            restored=Path(tmp)/"restored.mkv"
            _restore_base(output,restored,_inspect(output)[5])
            from .operations import _files_equal
            if not _files_equal(base,restored):
                raise fail("metadata rewrite failed exact-base verification.")
        else:
            os.replace(base,output)
