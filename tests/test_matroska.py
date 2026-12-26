"""Real, independently parsed MKV carrier regression fixtures.

FFmpeg is test-only; the application does not invoke it or remux videos.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from twisted_mirror.host_formats import scan_host
from twisted_mirror.matroska import _inspect, void_header, TRACKS, CLUSTER, INFO, TAGS, CUES, CHAPTERS
from twisted_mirror.capsule import decode_capsule, inspect_capsules
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images, remove_capsules, remove_selected_capsules
from twisted_mirror.native_metadata import NativeMetadataDocument
from twisted_mirror.errors import TwistedMirrorError


def run(*args):
    return subprocess.run([str(x) for x in args],check=True,capture_output=True,timeout=30).stdout


def probe(path):
    return json.loads(run("ffprobe","-v","error","-show_streams","-show_format","-show_chapters","-of","json",path))


def media_hash(path,seek=False):
    return run("ffmpeg","-v","error",*(("-ss","0.8") if seek else ()), "-i",path,
               "-map","0:v","-map","0:a","-map","0:s?","-c","copy","-f","streamhash","-hash","sha256","-")


@pytest.fixture
def mkv_host(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("Optional independent Matroska fixture generator unavailable")
    sub=tmp_path/"sub.srt";sub.write_text("1\n00:00:00,000 --> 00:00:01,900\nFixture subtitle\n")
    meta=tmp_path/"chapters.txt";meta.write_text(";FFMETADATA1\ntitle=OriginalTitle\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=2000\ntitle=ChapterA\n")
    font=tmp_path/"font.ttf"
    system_font=Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    # Real font when available; other platforms exercise a generic attachment.
    if system_font.is_file():
        shutil.copyfile(system_font,font)
    else:
        font=tmp_path/"note.txt";font.write_text("Preserve this attachment")
    from PIL import Image
    art=tmp_path/"cover.png";Image.new("RGB",(20,20),"orange").save(art)
    host=tmp_path/"original.mkv"
    run("ffmpeg","-y","-v","error","-f","lavfi","-i","testsrc2=size=128x96:rate=12:duration=2",
        "-f","lavfi","-i","sine=frequency=480:duration=2","-i",sub,"-f","ffmetadata","-i",meta,
        "-map","0:v","-map","1:a","-map","2:s","-map_metadata","3","-map_chapters","3",
        "-c:v","ffv1","-c:a","flac","-c:s","srt","-attach",font,"-metadata:s:t:0",
        "mimetype="+("application/x-truetype-font" if font.suffix==".ttf" else "text/plain"),
        "-attach",art,"-metadata:s:t:0","filename="+font.name,"-metadata:s:t:1","mimetype=image/png","-metadata:s:t:1","filename="+art.name,host)
    return host


@pytest.mark.parametrize("with_attachments",[True,False])
def test_mkv_native_seekable_reversible(tmp_path,mkv_host,with_attachments):
    host=mkv_host
    if not with_attachments:
        host=tmp_path/"no-attachments.mkv"
        run("ffmpeg","-v","error","-i",mkv_host,"-map","0:v","-map","0:a","-map","0:s","-c","copy",host)
    original=host.read_bytes()
    target=tmp_path/"capsule.txt";target.write_text("Native attachment capsule")
    other=tmp_path/"second.txt";other.write_text("Second capsule")
    output=tmp_path/"embedded.mkv"
    result=embed_images(host,[target,other],output,BuildOptions("standard_text",65536),target_passwords=["pw",None])
    assert result.details["host_restores_exactly"]
    ids=result.details["capsule_ids"]
    assert decode_capsule(output,max_target_bytes=32*1024*1024,password="pw",capsule_id=ids[0]).data==target.read_bytes()
    assert decode_capsule(output,max_target_bytes=32*1024*1024,capsule_id=ids[1]).data==other.read_bytes()
    assert scan_host(output).format=="mkv" and not scan_host(output).read_only_reason
    # Compare complete original media packets and a seek-window independently.
    assert media_hash(host)==media_hash(output)
    assert media_hash(host,True)==media_hash(output,True)
    # Actually decode video/audio, rather than merely copying compressed packets.
    for seek in ((),("-ss","0.8")):
        def decoded(path):
            return run("ffmpeg","-v","error",*seek,"-i",path,"-map","0:v:0","-map","0:a:0","-f","framemd5","-")
        assert decoded(host)==decoded(output)
    p0,p1=probe(host),probe(output)
    assert p0["chapters"]==p1["chapters"]
    assert p0["format"]["tags"]==p1["format"]["tags"]
    names=lambda probe_result: {s.get("tags",{}).get("filename") for s in probe_result["streams"] if s.get("tags",{}).get("filename")}
    assert names(p0)<=names(p1)
    assert any(n.startswith("TwistedMirror-") and n!="TwistedMirror-recovery-v1.bin" for n in names(p1))
    # Verify existing native attachments' exact bytes/UIDs and metadata,
    # including cover art represented as a video stream by some readers.
    before={n:(uid,original[data.data:data.end]) for n,uid,data,*_ in _inspect(host)[3]}
    changed=output.read_bytes()
    after={n:(uid,changed[data.data:data.end]) for n,uid,data,*_ in _inspect(output)[3]}
    assert all(after[n]==value for n,value in before.items())
    # All media and metadata elements kept at the same offsets.
    keep={TRACKS,CLUSTER,INFO,TAGS,CUES,CHAPTERS}
    base_top=[x for x in _inspect(host)[2] if x.id in keep]
    out_top=[x for x in _inspect(output)[2] if x.id in keep]
    assert base_top==out_top and all(original[x.start:x.end]==changed[x.start:x.end] for x in base_top)
    # Append to embedded source and selectively remove while retaining locked IDs.
    added=tmp_path/"appended.mkv"
    added_id=embed_images(output,[other],added,BuildOptions("standard_text",65536),append_existing=True).details["capsule_ids"][0]
    partial=tmp_path/"partial.mkv";remove_selected_capsules(added,partial,[ids[1]])
    assert {c.capsule_id for c in inspect_capsules(partial,max_payload_bytes=32*1024*1024)}=={ids[0],added_id}
    assert decode_capsule(partial,max_target_bytes=32*1024*1024,password="pw",capsule_id=ids[0]).data==target.read_bytes()
    restored=tmp_path/"restored.mkv";remove_capsules(partial,restored)
    assert restored.read_bytes()==original
    assert host.read_bytes()==original


def test_mkv_metadata_safe_width_and_recovery(tmp_path,mkv_host):
    target=tmp_path/"payload.txt";target.write_text("payload")
    output=tmp_path/"embedded.mkv"
    embed_images(mkv_host,[target],output,BuildOptions("standard_text",65536))
    doc=NativeMetadataDocument(output)
    assert doc.fields["Segment title"]=="OriginalTitle"
    assert any(k.startswith("Attachment · ") for k in doc.fields)
    assert not doc.read_only_reason
    with pytest.raises(TwistedMirrorError,match="bytes"):
        doc.set_field("Segment title","short")
    with pytest.raises(TwistedMirrorError,match="inspect-only"):
        doc.set_field(next(k for k in doc.fields if k.startswith("Attachment · ")),"bad")
    doc.set_field("Segment title","Revised_Title")
    edited=tmp_path/"edited.mkv";doc.save(edited)
    assert probe(edited)["format"]["tags"]["title"]=="Revised_Title"
    assert decode_capsule(edited,max_target_bytes=32*1024*1024).data==target.read_bytes()
    expected=tmp_path/"edited-original.mkv"
    original_editor=NativeMetadataDocument(mkv_host)
    original_editor.set_field("Segment title","Revised_Title");original_editor.save(expected)
    clean=tmp_path/"clean.mkv";remove_capsules(edited,clean)
    assert clean.read_bytes()==expected.read_bytes()


def test_mkv_tampered_base_refuses_removal(tmp_path,mkv_host):
    target=tmp_path/"payload.txt";target.write_text("payload")
    output=tmp_path/"embedded.mkv"
    embed_images(mkv_host,[target],output,BuildOptions("standard_text",65536))
    cluster=next(x for x in _inspect(output)[2] if x.id==CLUSTER)
    with output.open("rb+") as stream:
        stream.seek(cluster.end-1);b=stream.read(1);stream.seek(cluster.end-1);stream.write(bytes([b[0]^1]))
    bad=output.read_bytes();dest=tmp_path/"refused.mkv"
    with pytest.raises(TwistedMirrorError,match="checksum"):
        remove_capsules(output,dest)
    assert not dest.exists() and output.read_bytes()==bad

def test_mkv_unsupported_seekhead_fails_closed(tmp_path,mkv_host):
    host=tmp_path/"no-seek-head.mkv";data=bytearray(mkv_host.read_bytes())
    seek=_inspect(mkv_host)[2][0]
    head=void_header(seek.end-seek.start)
    data[seek.start:seek.start+len(head)]=head
    host.write_bytes(data)
    assert scan_host(host).read_only_reason
    target=tmp_path/"payload.txt";target.write_text("test")
    output=tmp_path/"refused.mkv"
    with pytest.raises(TwistedMirrorError,match="SeekHead"):
        embed_images(host,[target],output,BuildOptions("standard_text",65536))
    assert not output.exists() and host.read_bytes()==data

def test_mkv_unknown_segment_length_roundtrip(tmp_path,mkv_host):
    source=tmp_path/"unknown.mkv";data=bytearray(mkv_host.read_bytes())
    segment=_inspect(mkv_host)[1]
    unknown=((1 << (7*segment.size_width+1))-1).to_bytes(segment.size_width,"big")
    data[segment.size_pos:segment.data]=unknown
    source.write_bytes(data);assert _inspect(source)[1].unknown
    target=tmp_path/"unknown.txt";target.write_text("unknown length test")
    out=tmp_path/"unknown-embed.mkv";embed_images(source,[target],out,BuildOptions("standard_text",65536))
    assert _inspect(out)[1].unknown
    assert decode_capsule(out,max_target_bytes=32*1024*1024).data==target.read_bytes()
    restored=tmp_path/"unknown-restore.mkv";remove_capsules(out,restored)
    assert restored.read_bytes()==data


def _layout_fixture(tmp_path,host):
    from twisted_mirror.layout_storage import host_signature,replace_layout
    from twisted_mirror.organization import ROOT
    target=tmp_path/"target-layout.txt"; target.write_text("Layout capsule")
    out=tmp_path/"slot-layout.mkv"
    cid=embed_images(host,[target],out,BuildOptions("private_text",65536)).details["capsule_ids"][0]
    def snapshot(name):
        return {"version":1,"folders":{"folder:abc":name},"children":{ROOT:["folder:abc"],"folder:abc":[cid]},"sort_modes":{}}
    def raw(name):
        return json.dumps(snapshot(name),separators=(",",":")).encode()
    original=out.read_bytes()
    index=replace_layout(out,raw("Original folder"),expected_signature=host_signature(out))
    return target,out,cid,snapshot,raw,index,original


def test_mkv_fast_layout_bounded_and_reversible(tmp_path,mkv_host,monkeypatch):
    from twisted_mirror.layout_storage import host_signature,replace_layout,raw_layout,can_fast_save_layout
    from twisted_mirror import operations,layout_storage
    target,out,cid,snapshot,raw,index,_=_layout_fixture(tmp_path,mkv_host)
    assert can_fast_save_layout(out) and can_fast_save_layout(out,index.png_info)
    before=out.read_bytes();sig=host_signature(out)
    info=index.png_info
    assert raw_layout(out)==raw("Original folder")
    assert len(info.mkv_layout_slots)==2
    assert all(offset%4096==0 for offset,_ in info.mkv_layout_slots)
    # No full scan/rewrite/hash/index rebuild on cached fast path.
    def forbidden(*args,**kwargs):
        pytest.fail("unexpected full scan, rewrite, index or hash")
    from twisted_mirror import capsule
    with monkeypatch.context() as m:
        m.setattr(operations,"_write_host",forbidden)
        m.setattr(layout_storage,"sha256_file",forbidden)
        m.setattr(layout_storage,"scan_host",forbidden)
        m.setattr(capsule,"build_capsule_index",forbidden)
        index=replace_layout(out,raw("Changed folder"),expected_signature=sig,current_index=index)
    after=out.read_bytes()
    inactive=1-info.mkv_layout_active
    offset,capacity=info.mkv_layout_slots[inactive]
    assert host_signature(out)[0]==sig[0] and host_signature(out)[2:]==sig[2:]
    assert before[:offset]==after[:offset] and before[offset+capacity:]==after[offset+capacity:]
    assert index.png_info.mkv_layout_active==inactive
    assert raw_layout(out)==raw("Changed folder")
    assert b"Changed folder" not in after
    assert [x.capsule_id for x in index.inspections]==[cid]
    assert decode_capsule(out,max_target_bytes=32*1024*1024).data==target.read_bytes()
    assert media_hash(mkv_host)==media_hash(out) and media_hash(mkv_host,True)==media_hash(out,True)
    clean=tmp_path/"slot-restored.mkv";remove_capsules(out,clean)
    assert clean.read_bytes()==mkv_host.read_bytes()


@pytest.mark.parametrize("phase",["partial_body","complete_body","partial_header"])
def test_mkv_interrupted_slot_commit_recovers(tmp_path,mkv_host,monkeypatch,phase):
    import os,struct,hashlib
    from twisted_mirror import matroska
    from twisted_mirror.layout_storage import host_signature,replace_layout,raw_layout,can_fast_save_layout
    target,out,cid,snapshot,raw,index,_=_layout_fixture(tmp_path,mkv_host)
    def interrupted(stream,slot,generation,packed):
        pos,cap=slot
        stream.seek(pos+matroska.SLOT_HEADER.size)
        if phase=="partial_body":
            stream.write(packed[:max(1,len(packed)//2)])
        else:
            stream.write(packed)
        stream.flush();os.fsync(stream.fileno())
        if phase=="partial_header":
            header=matroska.SLOT_HEADER.pack(matroska.SLOT_MAGIC,generation,len(packed),hashlib.sha256(struct.pack(">QI",generation,len(packed))+packed).digest())
            stream.seek(pos);stream.write(header[:32]);stream.flush();os.fsync(stream.fileno())
        raise OSError("injected crash")
    with monkeypatch.context() as m:
        m.setattr(matroska,"_slot_write",interrupted)
        with pytest.raises(OSError,match="injected"):
            replace_layout(out,raw("Uncommitted folder"),expected_signature=host_signature(out),current_index=index)
    assert raw_layout(out)==raw("Original folder")
    assert can_fast_save_layout(out)
    assert decode_capsule(out,max_target_bytes=32*1024*1024).data==target.read_bytes()
    # A new open after interruption can commit to the inactive slot again.
    index=replace_layout(out,raw("Recovered folder"),expected_signature=host_signature(out))
    assert raw_layout(out)==raw("Recovered folder")
    clean=tmp_path/"clean-after-crash.mkv";remove_capsules(out,clean)
    assert clean.read_bytes()==mkv_host.read_bytes()


def test_mkv_dual_slot_layout_survives_atomic_operations(tmp_path,mkv_host):
    from twisted_mirror.layout_storage import raw_layout,can_fast_save_layout
    from twisted_mirror.operations import change_capsule_protection
    target,out,cid,snapshot,raw,index,_=_layout_fixture(tmp_path,mkv_host)
    def placed(old,new):
        value=snapshot("Staged duplicate")
        assert old==[cid] and len(new)==1
        value["children"]["folder:abc"].extend(new)
        return value
    added=tmp_path/"slot-appended.mkv"
    new=embed_images(out,[target],added,BuildOptions("private_text",65536),append_existing=True,layout_transform=placed).details["capsule_ids"][0]
    assert json.loads(raw_layout(added))["children"]["folder:abc"]==[cid,new]
    assert can_fast_save_layout(added)
    staged=json.loads(raw_layout(added));staged["folders"]["folder:abc"]="Staged protection"
    change_capsule_protection(added,{cid:target},[cid],password="pw",hide_encrypted_details=True,max_target_bytes=32*1024*1024,layout_snapshot=staged)
    assert json.loads(raw_layout(added))==staged
    assert decode_capsule(added,max_target_bytes=32*1024*1024,capsule_id=cid,password="pw").data==target.read_bytes()
    partial=tmp_path/"slot-removed.mkv"
    staged["folders"]["folder:abc"]="Staged removal"
    remove_selected_capsules(added,partial,[new],layout_snapshot=staged)
    expected=snapshot("Staged removal")
    assert json.loads(raw_layout(partial))==expected
    doc=NativeMetadataDocument(partial)
    assert any(r["summary"]=="Internal TARGET layout (encoded)" for r in doc.rows())
    assert all("TwistedMirror-layout" not in k for k in doc.fields)
    doc.set_field("Segment title","Revised_Title")
    edited=tmp_path/"slot-metadata.mkv";doc.save(edited)
    assert raw_layout(edited)==raw_layout(partial) and can_fast_save_layout(edited)
    assert decode_capsule(edited,max_target_bytes=32*1024*1024,capsule_id=cid,password="pw").data==target.read_bytes()
    expected_base=tmp_path/"expected-base.mkv"
    base=NativeMetadataDocument(mkv_host);base.set_field("Segment title","Revised_Title");base.save(expected_base)
    clean=tmp_path/"slot-clean.mkv";remove_capsules(edited,clean)
    assert clean.read_bytes()==expected_base.read_bytes()


def test_mkv_corrupt_slots_fail_closed_but_capsules_readable(tmp_path,mkv_host):
    from twisted_mirror.layout_storage import host_signature,replace_layout,raw_layout,can_fast_save_layout
    target,out,cid,snapshot,raw,index,_=_layout_fixture(tmp_path,mkv_host)
    off,_=index.png_info.mkv_layout_slots[index.png_info.mkv_layout_active]
    with out.open("rb+") as f:
        f.seek(off);f.write(b"broken")
    assert raw_layout(out)==raw("Original folder") # previous valid generation
    off,_=index.png_info.mkv_layout_slots[1-index.png_info.mkv_layout_active]
    with out.open("rb+") as f:
        f.seek(off);f.write(b"broken")
    assert not can_fast_save_layout(out)
    with pytest.raises(TwistedMirrorError,match="both embedded"):
        raw_layout(out)
    assert decode_capsule(out,max_target_bytes=32*1024*1024).data==target.read_bytes()
    bad=out.read_bytes()
    with pytest.raises(TwistedMirrorError,match="both embedded"):
        replace_layout(out,raw("Do not overwrite"),expected_signature=host_signature(out))
    assert out.read_bytes()==bad
    clean=tmp_path/"clean-corrupt-slots.mkv";remove_capsules(out,clean)
    assert clean.read_bytes()==mkv_host.read_bytes()


def test_mkv_slot_growth_uses_verified_reallocation(tmp_path,mkv_host):
    import random,string
    from twisted_mirror.layout_storage import host_signature,replace_layout,raw_layout
    target,out,cid,snapshot,raw,index,_=_layout_fixture(tmp_path,mkv_host)
    rng=random.Random(137)
    value=snapshot("Many folders")
    for i in range(1200):
        folder="folder:"+str(i)
        value["folders"][folder]="".join(rng.choices(string.ascii_letters,k=120))
        value["children"][""].append(folder)
        value["children"][folder]=[]
    large=json.dumps(value,separators=(",",":")).encode()
    old=index.png_info.mkv_layout_slots[0][1]
    index=replace_layout(out,large,expected_signature=host_signature(out),current_index=index)
    assert index.png_info.mkv_layout_slots[0][1]>old
    assert raw_layout(out)==large
    stale=host_signature(out)
    index=replace_layout(out,raw("After growth"),expected_signature=stale,current_index=index)
    with pytest.raises(TwistedMirrorError,match="HOST changed"):
        replace_layout(out,raw("Stale write"),expected_signature=stale,current_index=index)
    assert raw_layout(out)==raw("After growth")
    clean=tmp_path/"slot-grown-clean.mkv";remove_capsules(out,clean)
    assert clean.read_bytes()==mkv_host.read_bytes()


def test_184_mkv_folder_import_fresh_append_and_exact_restoration(tmp_path,mkv_host,monkeypatch):
    from twisted_mirror.pending_folders import PendingTree,scan_import
    from twisted_mirror.layout_storage import parse_layout,can_fast_save_layout
    from twisted_mirror import layout_storage
    source=tmp_path/"Import";(source/"Nested").mkdir(parents=True);(source/"Empty").mkdir()
    (source/"Nested/x.txt").write_text("nested")
    (source/"x.txt").write_text("root")
    output=tmp_path/"folder-import.mkv"
    def forbidden(*args,**kwargs):pytest.fail("unnecessary standalone layout write")
    monkeypatch.setattr(layout_storage,"replace_layout",forbidden)
    batch=scan_import(PendingTree(),[source],mkv_host,10000)
    paths=[p for p,_ in batch.files];expected=[(m,batch.tree.stamps[p]) for p,m in batch.files]
    result=embed_images(mkv_host,paths,output,BuildOptions("private_text",65536),
        target_passwords=["pw",None],expected_sources=expected,
        layout_transform=lambda old,new:batch.tree.embedded_snapshot(paths,new))
    saved=parse_layout(output)
    assert "Empty" in saved["folders"].values() and can_fast_save_layout(output)
    assert media_hash(mkv_host)==media_hash(output) and media_hash(mkv_host,True)==media_hash(output,True)
    for path,cid,pw in zip(paths,result.details["capsule_ids"],["pw",None],strict=True):
        assert decode_capsule(output,max_target_bytes=10000,capsule_id=cid,password=pw).data==path.read_bytes()
    appended=tmp_path/"folder-appended.mkv"
    second=embed_images(output,paths,appended,BuildOptions("private_text",65536),append_existing=True,
        expected_sources=expected,layout_transform=lambda old,new:batch.tree.embedded_snapshot(paths,new,saved))
    combined=parse_layout(appended)
    assert [combined["folders"][t] for t in combined["children"][""]]==["Import","Import (2)"]
    assert can_fast_save_layout(appended)
    clean=tmp_path/"folder-restore.mkv";remove_capsules(appended,clean)
    assert clean.read_bytes()==mkv_host.read_bytes()
