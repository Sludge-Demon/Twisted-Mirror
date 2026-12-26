import json
import pytest
from PIL import Image

from twisted_mirror.organization import Organization, ROOT, sidecar_path
from twisted_mirror.layout_storage import raw_layout, layout_chunks, parse_layout
from twisted_mirror.errors import TwistedMirrorError
from twisted_mirror.operations import _write_host, _strip_host
from twisted_mirror.constants import LAYOUT_OWNER


def _png(path, color="navy"):
    Image.new("RGB",(24,18),color).save(path)
    return path.read_bytes()


def _clean(host, tmp_path):
    output=tmp_path/"base-check.png"
    _strip_host(host,output,capsule_ids={LAYOUT_OWNER})
    return output.read_bytes()


def test_nested_tree_undo_redo_and_reconciliation(tmp_path):
    host=tmp_path/"host.png";original=_png(host)
    org=Organization(host,["id1","id2","id3"])
    a=org.create("Bestiary")
    org.move(["id1","id2"],a)
    org.current=a
    b=org.create("Monsters")
    org.move(["id2"],b)
    assert org.descendants(a)==["id2","id1"]
    assert org.ancestry(b)==[ROOT,a,b]
    with pytest.raises(TwistedMirrorError):org.move([a],b)
    assert org.history()
    assert org.children[a]==[b,"id1","id2"]
    assert org.history(True)
    org.rename(b,"Creatures")
    org.dissolve(b)
    assert org.children[a]==["id1","id2"]
    # HOST alone contains organization, even across a rename/move.
    moved=tmp_path/"moved.png";host.rename(moved)
    reloaded=Organization(moved,["id2","id3","id4"])
    assert reloaded.children[a]==["id2"]
    assert reloaded.children[ROOT]==[a,"id3","id4"]
    assert _clean(moved,tmp_path)==original
    assert not sidecar_path(host).exists() and not sidecar_path(moved).exists()
    assert b"Bestiary" not in moved.read_bytes()
    payload=json.loads(raw_layout(moved))
    assert set(payload)=={"version","folders","children","sort_modes"}
    assert "id1" not in reloaded.children[a]


def test_atomic_conflict_and_invalid_layout_preserve_source(tmp_path):
    host=tmp_path/"host.png";_png(host)
    a=Organization(host,["a"]);b=Organization(host,["a"])
    a.create("first")
    before=host.read_bytes()
    with pytest.raises(TwistedMirrorError,match="changed"):
        b.create("second")
    assert b.children[ROOT]==["a"] and not b.folders
    assert host.read_bytes()==before
    bad={"version":1,"folders":{"folder:a":"A","folder:b":"B"},"children":{"":[],"folder:a":["folder:b"],"folder:b":["folder:a"]}}
    corrupted=tmp_path/"bad.png"
    _write_host(host,corrupted,layout_chunks(json.dumps(bad).encode()),remove={LAYOUT_OWNER})
    c=Organization(corrupted,["a"])
    assert c.error and c.children[ROOT]==["a"]
    before=corrupted.read_bytes()
    with pytest.raises(TwistedMirrorError):c.create("blocked")
    assert corrupted.read_bytes()==before
    assert parse_layout(corrupted)==bad


def test_move_and_sort_order_persistence(tmp_path):
    host=tmp_path/"h.png";original=_png(host)
    org=Organization(host,["1","2","3","4"])
    folder=org.create("nested")
    org.move(["3","4"],ROOT,"1")
    assert org.children[ROOT]==[folder,"3","4","1","2"]
    org.move(["4","1"],folder)
    assert org.children[folder]==["4","1"]
    with pytest.raises(TwistedMirrorError):
        org.create("nested")
    assert org.children[ROOT]==[folder,"3","2"]
    new=tmp_path/"new.png";new_original=_png(new,"red")
    org.copy_to_new_host(new,["1","2","3","4","5"],{"5":folder})
    assert Organization(new,["1","2","3","4","5"]).children[folder]==["4","1","5"]
    assert _clean(host,tmp_path)==original and _clean(new,tmp_path)==new_original


def test_legacy_migration_and_embedded_authority(tmp_path):
    host=tmp_path/"legacy.png";original=_png(host)
    legacy={"version":1,"folders":{"folder:k":"Private name"},"children":{"":["folder:k"],"folder:k":["a"]}}
    sidecar_path(host).write_text(json.dumps(legacy))
    org=Organization(host,["a"])
    assert org.imported_legacy and org.children["folder:k"]==["a"] and host.read_bytes()==original
    org.migrate_legacy()
    assert not org.imported_legacy and not sidecar_path(host).exists()
    assert b"Private name" not in host.read_bytes()
    assert Organization(host,["a"]).folders==legacy["folders"]
    assert _clean(host,tmp_path)==original
    # Stale/invalid sidecar cannot override the embedded authority.
    sidecar_path(host).write_text("invalid")
    newer=Organization(host,["a"]);assert not newer.error
    newer.rename("folder:k","Renamed")
    assert sidecar_path(host).read_text()=="invalid"
    assert Organization(host,["a"]).folders["folder:k"]=="Renamed"


def test_invalid_legacy_and_conflicting_migration_preserved(tmp_path):
    host=tmp_path/"legacy.png";original=_png(host)
    sidecar_path(host).write_text("broken")
    assert Organization(host,["a"]).error
    assert host.read_bytes()==original and sidecar_path(host).read_text()=="broken"
    legacy={"version":1,"folders":{"folder:a":"A"},"children":{"":["folder:a"],"folder:a":["a"]}}
    sidecar_path(host).write_text(json.dumps(legacy))
    org=Organization(host,["a"])
    sidecar_path(host).write_text("second edit")
    with pytest.raises(TwistedMirrorError,match="Legacy layout changed"):
        org.migrate_legacy()
    assert host.read_bytes()==original and sidecar_path(host).read_text()=="second edit"


def test_multipart_encoded_layout_and_missing_part_detected(tmp_path):
    import random,string
    from twisted_mirror.host_formats import scan_host
    from twisted_mirror.png_chunks import text_chunk_keyword
    from twisted_mirror.constants import LAYOUT_KEYWORD
    rng=random.Random(137)
    host=tmp_path/"base.jpg"
    Image.new("RGB",(24,18),"red").save(host)
    original=host.read_bytes()
    folders={"folder:"+str(i):"".join(rng.choices(string.ascii_letters+string.digits,k=120)) for i in range(1000)}
    snapshot={"version":1,"folders":folders,"children":{"":list(folders),**{key:[] for key in folders}}}
    raw=json.dumps(snapshot).encode()
    chunks=list(layout_chunks(raw));assert len(chunks)>1
    assert all(len(c)<65500 for c in chunks)
    embedded=tmp_path/"layout.jpg"
    _write_host(host,embedded,chunks)
    assert raw_layout(embedded)==raw
    assert all(name.encode() not in embedded.read_bytes() for name in list(folders.values())[:10])
    assert sum(text_chunk_keyword(embedded,c)==LAYOUT_KEYWORD for c in scan_host(embedded).chunks)==len(chunks)
    restored=tmp_path/"restored.jpg";_strip_host(embedded,restored)
    assert restored.read_bytes()==original
    broken=tmp_path/"broken.jpg";_write_host(host,broken,chunks[:-1])
    with pytest.raises(TwistedMirrorError,match="incomplete"):
        raw_layout(broken)
    org=Organization(broken,[])
    assert org.error
    old=broken.read_bytes()
    with pytest.raises(TwistedMirrorError):
        org.create("blocked")
    assert broken.read_bytes()==old


def test_failed_verification_preserves_host_and_legacy(tmp_path,monkeypatch):
    from twisted_mirror import operations
    host=tmp_path/"legacy.png";original=_png(host)
    legacy={"version":1,"folders":{"folder:k":"Private name"},"children":{"":["folder:k"],"folder:k":[]}}
    sidecar_path(host).write_text(json.dumps(legacy))
    org=Organization(host,[])
    monkeypatch.setattr(operations,"_files_equal",lambda *args:False)
    with pytest.raises(TwistedMirrorError,match="restore exactly"):
        org.rename("folder:k","New name")
    assert host.read_bytes()==original
    assert org.folders["folder:k"]=="Private name"
    assert json.loads(sidecar_path(host).read_text())==legacy
    assert not list(tmp_path.glob("*.tm-write.lock"))



def test_183_folders_first_manual_boundaries_and_nested_moves(tmp_path):
    host=tmp_path/"host.png";original=_png(host)
    org=Organization(host,["A","B","C","D"],deferred=True)
    f1=org.create("First")
    f2=org.create("Second")
    assert org.children[ROOT]==[f1,f2,"A","B","C","D"]
    assert org.category_tokens(ROOT,f1)==[f1,f2]
    assert org.category_tokens(ROOT,"A")==["A","B","C","D"]
    # A folder already at the end of the folder category or a capsule
    # already first in its own category cannot change visible/manual order.
    snapshot=org.snapshot();revision=org.revision;undo=len(org.undo_stack)
    org.move([f2],ROOT,"C")
    org.move(["A"],ROOT,f1)
    assert org.snapshot()==snapshot and org.revision==revision and len(org.undo_stack)==undo
    # An insertion anchor that is itself selected is interpreted against
    # the original gap before selected IDs are removed.
    org.move(["A","C"],ROOT,"C")
    assert org.children[ROOT]==[f1,f2,"B","A","C","D"]
    org.move([f1],ROOT,"D")
    assert org.children[ROOT]==[f2,f1,"B","A","C","D"]
    org.move(["D"],ROOT,f2)
    assert org.children[ROOT]==[f2,f1,"D","B","A","C"]
    # A mixed group is allowed when moving into a folder; categories split
    # predictably while sibling order is preserved within each.
    org.move([f1,"B"],f2)
    assert org.children[ROOT]==[f2,"D","A","C"]
    assert org.children[f2]==[f1,"B"]
    org.current=f2
    f3=org.create("Third")
    org.move(["A"],f2)
    assert org.children[f2]==[f1,f3,"B","A"]
    org.dissolve(f2)
    assert org.children[ROOT]==[f1,f3,"D","C","B","A"]
    assert org.current==ROOT
    assert org.history() and org.children[f2]==[f1,f3,"B","A"]
    assert org.history(True) and org.children[ROOT]==[f1,f3,"D","C","B","A"]
    assert host.read_bytes()==original
    org._save()
    restored=Organization(host,org.ids,deferred=True)
    assert restored.snapshot()==org.snapshot() and not restored.dirty
    assert _clean(host,tmp_path)==original


@pytest.mark.parametrize("legacy",[False,True])
def test_183_mixed_layout_normalizes_without_write(tmp_path,legacy):
    base=tmp_path/"base.png";original=_png(base)
    host=tmp_path/"host.png"
    f1,f2,sub="folder:one","folder:two","folder:sub"
    mixed={"version":1,"folders":{f1:"One",f2:"Two",sub:"Sub"},
           "children":{ROOT:["C",f1,"missing","A",f2],f1:["B",sub],f2:[],sub:[]},
           "sort_modes":{ROOT:"name",f1:"size"}}
    if legacy:
        host.write_bytes(original)
        sidecar_path(host).write_text(json.dumps(mixed))
    else:
        _write_host(base,host,layout_chunks(json.dumps(mixed).encode()))
    before=host.read_bytes();stat=host.stat()
    org=Organization(host,["A","B","C","D"],deferred=True)
    assert not org.error and not org.dirty and org.revision==0 and not org.undo_stack
    assert org.children[ROOT]==[f1,f2,"C","A","D"]
    assert org.children[f1]==[sub,"B"] and org.sort_modes==mixed["sort_modes"]
    assert host.read_bytes()==before and host.stat().st_mtime_ns==stat.st_mtime_ns
    if legacy:
        assert org.imported_legacy and json.loads(sidecar_path(host).read_text())==mixed
    else:
        assert parse_layout(host)==mixed
    org.rename(f1,"Renamed")
    org._save()
    assert parse_layout(host)==org.snapshot() and not org.dirty
    assert not sidecar_path(host).exists() and _clean(host,tmp_path)==original


def test_183_copy_to_new_host_only_interleaving_is_not_a_rewrite(tmp_path,monkeypatch):
    base=tmp_path/"base.png";_png(base)
    old=tmp_path/"old.png";new=tmp_path/"new.png"
    f1,f2="folder:a","folder:b"
    mixed={"version":1,"folders":{f1:"One",f2:"Two"},
           "children":{ROOT:["A",f1,"B",f2],f1:[],f2:[]}}
    chunks=list(layout_chunks(json.dumps(mixed).encode()))
    _write_host(base,old,chunks);_write_host(base,new,chunks)
    org=Organization(old,["A","B"],deferred=True)
    before=new.read_bytes();stat=new.stat()
    def fail(*args,**kwargs): pytest.fail("unnecessary metadata Save As layout rewrite")
    with monkeypatch.context() as m:
        m.setattr(Organization,"_save",fail)
        assert org.copy_to_new_host(new,["A","B"]) is None
    assert new.read_bytes()==before and new.stat().st_mtime_ns==stat.st_mtime_ns
    # Do not hide genuinely missing/additional IDs by comparing reconciled
    # in-memory snapshots instead of the actual stored layout.
    org.copy_to_new_host(new,["A","B","C"])
    assert parse_layout(new)["children"][ROOT]==[f1,f2,"A","B","C"]


def test_183_duplicate_nested_folders_keep_category_orders(tmp_path):
    host=tmp_path/"host.png";_png(host)
    org=Organization(host,["A","B","C"],deferred=True)
    f=org.create("Parent");org.current=f
    sub=org.create("Child");org.move(["B"],sub);org.move(["A"],f)
    org.set_sort_mode("lock")
    org.current=ROOT
    org.paste_duplicates([f,"C"],{"A":"A2","B":"B2","C":"C2"},ROOT)
    duplicate=next(token for token,name in org.folders.items() if name=="Parent (2)")
    child=next(token for token in org.children[duplicate] if token in org.folders)
    assert org.children[ROOT]==[f,duplicate,"C","C2"]
    assert org.children[duplicate]==[child,"A2"]
    assert org.children[child]==["B2"]
    assert org.sort_modes[duplicate]=="lock" and not org.undo_stack
