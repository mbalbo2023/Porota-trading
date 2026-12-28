"""Source-only, same-document bounded captures never imply universal audit."""
from scripts import rc6_trader_same_cut_source as source
from scripts import rc6_trader_bounded_postflight as existing
from rc6_trader_dashboard.navigation import CANONICAL_PATHS


def test_explicit_inventory_preserves_every_canonical_view_without_assuming_tables():
    inventory=source.source_inventory()
    assert tuple(row["route"] for row in inventory["views"]) == tuple(CANONICAL_PATHS)
    assert set(inventory["supported_cases"]) == set(existing.CASE_IDS)
    assert len(inventory["views"]) == 50
    assert inventory["source_scope_complete"] is False
    assert inventory["universal_sql_state"] == "NO_VERIFICADO"
    assert all(row["table_inventory_complete"] is False for row in inventory["views"])


def test_source_plan_fixed_cases_not_browser_discovery():
    assert source.case_plan("positions") == {
        "case":"positions","route":"/riesgo/posiciones","variant":"positions",
        "source_kind":"SQL","sample_tables":{"main-table":"main-table"},
        "source_scope_complete":False,
    }
    assert source.case_plan("fci")["sample_tables"] == {}
    assert source.case_plan("budget")["sample_tables"] == {}


def test_capture_requires_valid_fixed_case():
    import pytest
    with pytest.raises(ValueError,match="CASE_SCOPE"):
        source.capture_same_document("/not-used", "../escape",expected_release_sha="a"*40,expected_release_tree="b"*40)


def _setup(monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA","a"*40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA","b"*40)
    return {"expected_release_sha":"a"*40,"expected_release_tree":"b"*40}


def test_same_document_exact_one_real_read_only_bridge(tmp_path,monkeypatch):
    import hashlib
    import json
    from tests import test_rc6_trader_same_cut_family_render as fixture
    from tests.test_rc6_trader_bounded_postflight import fixture as clocks
    args=_setup(monkeypatch)
    db=fixture.db.__wrapped__(tmp_path,monkeypatch)
    before=hashlib.sha256(db.read_bytes()).hexdigest()
    original=existing._capture_bridge
    seen=[]
    def once(*a,**k):
        seen.append(True)
        return original(*a,**k)
    monkeypatch.setattr(existing,"_capture_bridge",once)
    receipt,raw=source.capture_same_document(db,"family-ACCIONES",now=clocks.NOW,**args)
    assert len(seen)==1
    assert receipt["state"]=="OBSERVED" and existing.validate_case(receipt,"family-ACCIONES",**args)
    assert type(raw) is bytes and hashlib.sha256(raw).hexdigest()==receipt["digests"]["document_sha256"]
    assert "<html" not in json.dumps(receipt) and str(db) not in json.dumps(receipt)
    assert receipt["source_scope_complete"] is False and receipt["universal_sql_state"]=="NO_VERIFICADO"
    assert hashlib.sha256(db.read_bytes()).hexdigest()==before


def test_known_paper_red_never_releases_private_document(tmp_path,monkeypatch):
    import sqlite3
    from tests import test_rc6_trader_same_cut_family_render as fixture
    from tests.test_rc6_trader_bounded_postflight import fixture as clocks
    args=_setup(monkeypatch)
    db=fixture.db.__wrapped__(tmp_path,monkeypatch)
    with sqlite3.connect(db) as c:
        c.execute("UPDATE observer_state SET real_orders_sent=1 WHERE id=1")
    receipt,raw=source.capture_same_document(db,"family-ACCIONES",now=clocks.NOW,**args)
    assert receipt["state"]=="BLOQUEADO" and raw is None


def test_new_wrapper_rejects_substituted_document_or_wrong_identity(tmp_path,monkeypatch):
    import pytest
    from tests import test_rc6_trader_same_cut_family_render as fixture
    from tests.test_rc6_trader_bounded_postflight import fixture as clocks
    args=_setup(monkeypatch)
    db=fixture.db.__wrapped__(tmp_path,monkeypatch)
    receipt,raw=source.capture_same_document(db,"family-ACCIONES",now=clocks.NOW,**args)
    monkeypatch.setattr(existing,"capture_case_with_document",lambda *a,**k:(receipt,raw+b"<!--drift-->"))
    with pytest.raises(ValueError,match="SOURCE_SAME_DOCUMENT_MISMATCH"):
        source.capture_same_document(db,"family-ACCIONES",now=clocks.NOW,**args)
    monkeypatch.setattr(existing,"capture_case_with_document",lambda *a,**k:(receipt,raw))
    with pytest.raises(ValueError,match="SOURCE_RECEIPT_UNVERIFIED"):
        source.capture_same_document(db,"family-CEDEARS",now=clocks.NOW,**args)


def test_navigation_drift_is_never_new_automatic_source_scope(monkeypatch):
    import pytest
    from rc6_trader_dashboard import navigation
    monkeypatch.setitem(navigation.CANONICAL_PATHS,"/unexpected",("x","y"))
    with pytest.raises(ValueError,match="SOURCE_VIEW_INVENTORY_DRIFT"):
        source.source_inventory()


def test_private_field_sink_only_after_successful_exact_position_validation(tmp_path,monkeypatch):
    from tests.test_rc6_trader_same_cut_position_render import fixture as positions
    args=_setup(monkeypatch)
    db=positions.database.__wrapped__(tmp_path)
    original=existing._capture_bridge
    seen=[]
    def bridge(*a,private_fields_sink=None,**k):
        seen.append(True)
        # Synthetic private plan handoff, not a source-value proof. The
        # separately owned position adapter supplies the real field facts.
        proof,raw=original(*a,**k)
        entries=[{"row_id":"synthetic", "row_fields":[], "detail_fields":[]}
                 for _ in range(proof["sampled_rows"])]
        private_fields_sink({"main-table":entries})
        return proof,raw
    monkeypatch.setattr(existing,"_capture_bridge",bridge)
    private=[]
    receipt,raw=source.capture_same_document(db,"positions",now=positions.NOW,
                                              private_fields_sink=private.append,**args)
    assert seen==[True] and receipt["state"]=="OBSERVED" and raw
    assert len(private)==1 and len(private[0]["main-table"])==receipt["samples"][0]["sampled_rows"]
    assert "main-table" not in receipt["components"]


def test_corrupt_position_capture_cannot_leak_pending_private_plan(tmp_path,monkeypatch):
    from tests.test_rc6_trader_same_cut_position_render import fixture as positions
    args=_setup(monkeypatch)
    db=positions.database.__wrapped__(tmp_path)
    original=existing._capture_bridge
    def bridge(*a,private_fields_sink=None,**k):
        private_fields_sink({"main-table":[]})
        proof,raw=original(*a,**k)
        return proof,raw+b"<!--not-the-validated-document-->"
    monkeypatch.setattr(existing,"_capture_bridge",bridge)
    private=[]
    receipt,raw=source.capture_same_document(db,"positions",now=positions.NOW,
                                              private_fields_sink=private.append,**args)
    assert receipt["state"]=="BLOQUEADO" and raw is None and private==[]


def test_case_route_drift_is_not_a_source_plan(monkeypatch):
    import pytest
    schema,_,kind=existing.CASES["positions"]
    monkeypatch.setitem(existing.CASES,"positions",(schema,"/other-route",kind))
    with pytest.raises(ValueError,match="SOURCE_CASE_INVENTORY_DRIFT"):
        source.case_plan("positions")


def test_private_plan_count_mismatch_cannot_leave_the_source_capture(tmp_path,monkeypatch):
    from tests.test_rc6_trader_same_cut_position_render import fixture as positions
    args=_setup(monkeypatch)
    db=positions.database.__wrapped__(tmp_path)
    original=existing._capture_bridge
    def bridge(*a,private_fields_sink=None,**k):
        proof,raw=original(*a,**k)
        assert proof["sampled_rows"]>0
        private_fields_sink({"main-table":[]})
        return proof,raw
    monkeypatch.setattr(existing,"_capture_bridge",bridge)
    private=[]
    receipt,raw=source.capture_same_document(db,"positions",now=positions.NOW,
                                              private_fields_sink=private.append,**args)
    assert receipt["state"]=="BLOQUEADO" and raw is None and private==[]


def test_expanded_case_producers_survive_private_wire_without_exporting_values(tmp_path,monkeypatch):
    from scripts import rc6_dashboard_playwright_postdeploy as browser
    from tests import test_rc6_trader_bounded_postflight as integration
    args=_setup(monkeypatch)
    coords={"source_sha":args["expected_release_sha"],"source_tree":args["expected_release_tree"]}
    for case,provider in (("family-ACCIONES",integration.family),("scalping",integration.scalping),
                          ("decision",integration.decisions),("signals",integration.decisions),("fixed-income",integration.fi)):
        with monkeypatch.context() as m:
            folder=tmp_path/case; folder.mkdir()
            db=provider.db.__wrapped__(folder,m)
            pending=[]
            receipt,raw=source.capture_same_document(db,case,now=integration.fixture.NOW,
                private_fields_sink=pending.append,**args)
            assert receipt["state"]=="OBSERVED", (case, receipt["reason"])
            assert len(pending)==1 and len(pending[0]["main-table"])==receipt["samples"][0]["sampled_rows"]
            assert receipt["source_scope_complete"] is False
            wire=browser._same_document_wire(case,receipt,raw,pending[0],coords)
            assert browser._decode_same_document_wire(wire,case,coords)==(receipt,raw,pending[0])
