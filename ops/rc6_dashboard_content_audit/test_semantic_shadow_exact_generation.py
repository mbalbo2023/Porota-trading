"""No CURRENT substitution: pin the exact browser-rendered generation."""
from datetime import datetime,timedelta,timezone
import pytest

from semantic_shadow_witness import Gap,pinned_cut,cold_for_cut
from semantic_compare import rendered_signal_generation
from rc6_shadow_runtime.persistence import EvidenceFiles,digest
from rc6_shadow_runtime.timing import PUBLICATION_HISTORY_FILE

SHA,TREE="a"*40,"b"*40


def publish(files,at,n):
    report={"as_of":at.isoformat(),"real_orders_sent":0,"real_routes":"NOT_CALLED","cohort":n}
    status={**report,"configuration_fingerprint":"c"*64,"report_digest":digest(report)}
    ptr=files.publish_generation(report,status)
    return {**ptr,"source_as_of":at.isoformat()}


def test_retained_rendered_generation_kept_after_current_advances(tmp_path):
    now=datetime.now(timezone.utc)
    with EvidenceFiles(tmp_path) as files:
        first=publish(files,now,1)
        second=publish(files,now+timedelta(seconds=1),2)
        files.write(PUBLICATION_HISTORY_FILE,{"schema":"rc6.publication-history.v1","source_sha":SHA,"source_tree":TREE,
            "observations":[first,second]})
        assert files.read("CURRENT.json")["generation_id"]==second["generation_id"]
        pointer,cut=pinned_cut(files,first["generation_id"],SHA,TREE)
        assert pointer["generation_id"]==first["generation_id"] and cut["report"]["cohort"]==1
        with pytest.raises(Gap,match="NOT_IN_RETAINED_HISTORY"):
            pinned_cut(files,"f"*64,SHA,TREE)
        # A digest-checked envelope alone cannot establish its membership in
        # the publication history if its immutable content is altered.
        corrupted={**cut,"report":{**cut["report"],"cohort":99}}
        files.write("cut-"+first["generation_id"]+".json.gz",corrupted)
        with pytest.raises(Gap,match="GENERATION_MEMBER_MISMATCH"):
            pinned_cut(files,first["generation_id"],SHA,TREE)


def view(generations):
    return {"dialogs":[{"target":str(i),"content":{"fields":[("Generación",g)]}} for i,g in enumerate(generations)]}


def test_rendered_generation_requires_every_row_and_no_mixed_cuts():
    one,two="1"*64,"2"*64
    assert rendered_signal_generation(view([one,one]),{"0":None,"1":None})==one
    assert rendered_signal_generation(view([one,two]),{"0":None,"1":None}) is None
    assert rendered_signal_generation(view([one]),{"0":None,"1":None}) is None


def test_pending_wait_is_exact_reference_and_never_other_cut(monkeypatch):
    import rc6_shadow_runtime.cold_audit as cold
    import semantic_shadow_witness as witness
    ref={"schema":"rc6.computed-audit-reference.v2","source_as_of":"cut","configuration_fingerprint":"fp"}
    cut={"report":{"computed_report":ref},"status":{"computed_audit_contract":ref["schema"],"as_of":"cut",
            "computed_report_digest":None},"manifest":{"configuration_fingerprint":"fp"}}
    observed=[]
    def resolve(files,r):
        observed.append(r)
        return {"state":"PENDING"} if len(observed)==1 else {"state":"COMPLETE","computed_report":{"sha256":"ok"}}
    monkeypatch.setattr(cold,"resolve",resolve)
    monkeypatch.setattr(witness.time,"sleep",lambda _:None)
    monkeypatch.setattr(witness.time,"monotonic",lambda:0)
    record,_=cold_for_cut(None,cut,2)
    assert record=={"sha256":"ok"} and observed==[ref,ref]
    monkeypatch.setattr(cold,"resolve",lambda *_:{"state":"PENDING"})
    with pytest.raises(Gap,match="EXACT_UI_GENERATION_COLD_NOT_COMPLETE"):
        cold_for_cut(None,cut,0)
