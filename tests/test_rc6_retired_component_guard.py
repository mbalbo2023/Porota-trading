from hashlib import sha256
import pytest
from scripts.rc6_retired_component_guard import scan,load_custody

@pytest.mark.parametrize("rel,body",[
    ("rc6_shadow_runtime/worker.py",""),
    ("paper.py","from rc6_shadow_runtime import worker"),
    ("docker-compose.yml","  shadow:"),
    ("systemd/retired.service","ExecStart=python -m rc6_shadow_runtime"),
    ("README.md","Shadow is still required"),
    ("tests/old.py","from rc6_shadow_runtime import worker"),
    ("paper.py","from rc6_validation_dynamic import publish"),
    ("rc6_validation_truth.py",""),
    ("scripts/rc6_rootless_cold_recovery.py",""),
    ("paper.py","from scripts import rc6_rootless_cold_recovery"),
    ("paper.py","from scripts.rc6_cold2_successor import inspect"),
    ("paper.py","from rc6_validation_truth import claim"),
    ("rc6_m0_m11_audit.py",""),
    ("rc6_postclose_recovery.py",""),
    ("manual.py","from rc6_postclose_recovery import attest"),
    ("docs/active.md","Recibos M0 a M11"),
    ("systemd/milestone.service","ExecStart=python -m em_validation_campaign_rc6"),
    ("active.html","<div id='validation-M0-dialog'>"),
    ("active.py","CAMPAIGN='M0–M11'"),
])
def test_any_active_reference_is_denied(tmp_path,rel,body):
    p=tmp_path/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(body)
    assert scan(tmp_path,[rel])

def test_cosmetic_css_not_component(tmp_path):
    p=tmp_path/"style.css";p.write_text("box-shadow: none; text-shadow: none;")
    assert scan(tmp_path,["style.css"])==[]

def test_historical_digest_is_not_a_live_allowlist(tmp_path):
    rel="docs/audit/report.md";p=tmp_path/rel;p.parent.mkdir(parents=True);p.write_text("Historical Shadow incident")
    custody={rel:sha256(p.read_bytes()).hexdigest()}
    assert scan(tmp_path,[rel],custody)==[]
    p.write_text("Historical Shadow incident altered")
    assert scan(tmp_path,[rel],custody)[0]["reason"]=="HISTORICAL_CUSTODY_CHANGED"
    assert scan(tmp_path,[],custody)[0]["reason"]=="HISTORICAL_CUSTODY_MISSING"

def test_runtime_allowlist_cannot_be_injected(tmp_path):
    import json
    policy=tmp_path/"ops/policy/rc6-retired-component-custody-v1.json";policy.parent.mkdir(parents=True)
    policy.write_text(json.dumps({"schema":"rc6.retired-component-custody.v1","entries":{"paper.py":"0"*64}}))
    with pytest.raises(ValueError,match="CUSTODY_ENTRY_INVALID"):
        load_custody(tmp_path)


def test_ordinary_quality_controls_are_not_campaign_producers(tmp_path):
    rel="tests/test_deploy_identity.py";p=tmp_path/rel;p.parent.mkdir(parents=True)
    p.write_text("def test_deploy_validation_and_paper_exit(): pass\n")
    assert scan(tmp_path,[rel])==[]


def test_direct_scan_rejects_custody_on_executable(tmp_path):
    p=tmp_path/"paper.py"
    p.write_text("from rc6_shadow_runtime import worker")
    with pytest.raises(ValueError,match="CUSTODY_ENTRY_INVALID"):
        scan(tmp_path,["paper.py"],{"paper.py":sha256(p.read_bytes()).hexdigest()})


def test_custody_rejects_parent_directory_alias(tmp_path):
    docs=tmp_path/"docs"
    docs.mkdir()
    history=tmp_path/"other"
    history.mkdir()
    (history/"report.json").write_text('{"historical":"Shadow"}')
    (docs/"history").symlink_to(history,target_is_directory=True)
    rel="docs/history/report.json"
    custody={rel:sha256((tmp_path/rel).read_bytes()).hexdigest()}
    assert scan(tmp_path,[rel],custody)[0]["reason"]=="HISTORICAL_CUSTODY_CHANGED"


def write_json(path,payload):
    import json
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(payload,indent=2)+"\n")


@pytest.fixture
def retired_workflow_ledger(tmp_path):
    import json
    from pathlib import Path
    from scripts.rc6_retired_component_guard import WORKFLOW_LEDGER
    actual=Path(__file__).resolve().parents[1]/WORKFLOW_LEDGER
    path=tmp_path/WORKFLOW_LEDGER
    payload=json.loads(actual.read_text())
    write_json(path,payload)
    return WORKFLOW_LEDGER,path,payload


def test_ledger_allows_only_exact_reviewed_retirement_fields(tmp_path,retired_workflow_ledger):
    rel,path,payload=retired_workflow_ledger
    assert scan(tmp_path,[rel])==[]
    payload["active_note"]="activate rc6_shadow_runtime"
    write_json(path,payload)
    assert scan(tmp_path,[rel])[0]["reason"]=="RETIRED_REFERENCE"


@pytest.mark.parametrize("mutation",["row_change","unknown_path","duplicate_key","reactivated_path","missing_row","repeated_field"])
def test_ledger_custody_fails_closed(tmp_path,retired_workflow_ledger,mutation):
    from scripts.rc6_retired_component_guard import WORKFLOW_ROW_CUSTODY
    rel,path,payload=retired_workflow_ledger
    row=next(r for r in payload["retired"] if r["path"] in WORKFLOW_ROW_CUSTODY)
    if mutation=="row_change":
        row["reason"]="activate producer"
    elif mutation=="unknown_path":
        payload["retired"].append({"path":".github/workflows/new-shadow.yml"})
    elif mutation=="reactivated_path":
        live=tmp_path/row["path"]
        live.parent.mkdir(parents=True)
        live.write_text("")
    elif mutation=="missing_row":
        payload["retired"].remove(row)
    elif mutation=="repeated_field":
        payload["active_note"]={"path":row["path"]}
    write_json(path,payload)
    if mutation=="duplicate_key":
        path.write_text(path.read_text().replace('"retired": [','"retired": [],\n  "retired": [',1))
    assert scan(tmp_path,[rel])


def test_host_masks_are_negative_identities_only(tmp_path):
    from scripts.rc6_retired_component_guard import HOST_POLICY,RETIRED_OBSERVATION_UNITS
    path=tmp_path/HOST_POLICY
    payload={"schema_version":2,"retired_observation_unit_masks":list(RETIRED_OBSERVATION_UNITS)}
    write_json(path,payload)
    assert scan(tmp_path,[HOST_POLICY])==[]
    payload["active_note"]=RETIRED_OBSERVATION_UNITS[0]
    write_json(path,payload)
    assert scan(tmp_path,[HOST_POLICY])
    del payload["active_note"]
    write_json(path,payload)
    live=tmp_path/"systemd"/RETIRED_OBSERVATION_UNITS[0]
    live.parent.mkdir()
    live.write_text("")
    assert scan(tmp_path,[HOST_POLICY])
    live.unlink()
    payload["retired_observation_unit_masks"]=[]
    write_json(path,payload)
    assert scan(tmp_path,[HOST_POLICY])


def test_byma_dated_review_has_no_execution_authority(tmp_path):
    from scripts.rc6_retired_component_guard import BYMA_REVIEW,BYMA_REVIEWED_FOR
    path=tmp_path/BYMA_REVIEW
    payload={"schema":"porota-byma-authority-review-v1",
             "reviewed_at_utc":"2026-12-10T15:24:24Z",
             "reviewed_for":BYMA_REVIEWED_FOR,
             "decision_effect":"OBSERVE_ONLY","real_money_authorized":False}
    write_json(path,payload)
    assert scan(tmp_path,[BYMA_REVIEW])==[]
    payload["decision_effect"]="EXECUTE"
    write_json(path,payload)
    assert scan(tmp_path,[BYMA_REVIEW])


def test_exact_negative_scope_mutation_and_outside_use_fail_closed(tmp_path):
    from pathlib import Path
    rel="tests/test_rc6_graph_retirement.py"
    body=(Path(__file__).resolve().parents[1]/rel).read_bytes()
    target=tmp_path/rel
    target.parent.mkdir()
    target.write_bytes(body)
    assert scan(tmp_path,[rel])==[]
    target.write_bytes(body+b"\nretired = 'shadow_evaluations'\n")
    assert scan(tmp_path,[rel])[-1]["reason"]=="RETIRED_REFERENCE"
    target.write_bytes(body.replace(b"assert calls and all",b"assert not calls and all",1))
    assert scan(tmp_path,[rel])[0]["reason"]=="RETIRED_NEGATIVE_SCOPE_CHANGED"
    target.write_bytes(body.replace(b"def test_retired_graph_",b"@decorate\ndef test_retired_graph_",1))
    assert scan(tmp_path,[rel])[0]["reason"]=="RETIRED_NEGATIVE_SCOPE_CHANGED"
    target.unlink()
    assert scan(tmp_path,[rel])[0]["reason"]=="RETIRED_NEGATIVE_SCOPE_MISSING"


def test_neutral_alias_cannot_be_repurposed_in_other_active_module(tmp_path):
    rel="reintroduce.py"
    (tmp_path/rel).write_text("from rc6_iol_observation_paths import LEGACY_FILES\n")
    assert scan(tmp_path,[rel])[0]["reason"]=="RETIRED_NEGATIVE_IDENTITY_REFERENCE"
    assert any(hit["reason"]=="RETIRED_NEGATIVE_SCOPE_MISSING" for hit in scan(tmp_path,[rel],complete=True))


def test_new_byma_review_without_old_literal_is_not_held_by_old_custody(tmp_path):
    from scripts.rc6_retired_component_guard import BYMA_REVIEW
    write_json(tmp_path/BYMA_REVIEW,{"reviewed_for":"2027 calendar, observe only"})
    assert scan(tmp_path,[BYMA_REVIEW])==[]


def test_negative_test_shadowed_by_alternate_binding_fails_closed(tmp_path):
    from pathlib import Path
    rel="tests/test_rc6_graph_retirement.py"
    target=tmp_path/rel
    target.parent.mkdir()
    body=(Path(__file__).resolve().parents[1]/rel).read_bytes()
    target.write_bytes(body+b"\ntest_retired_graph_has_no_entrypoint_or_environment_authority = lambda: None\n")
    assert scan(tmp_path,[rel])[0]["reason"]=="RETIRED_NEGATIVE_SCOPE_CHANGED"


def test_read_only_archive_module_cannot_be_operationally_reused(tmp_path):
    from pathlib import Path
    rel="rc6_iol_observation_custody.py"
    source=(Path(__file__).resolve().parents[1]/rel).read_bytes()
    (tmp_path/rel).write_bytes(source)
    assert scan(tmp_path,[rel])==[]
    (tmp_path/rel).write_bytes(source.replace(b"os.O_RDONLY |",b"os.O_RDWR |",1))
    assert scan(tmp_path,[rel])[0]["reason"]=="RETIRED_NEGATIVE_SCOPE_CHANGED"
    other="active.py"
    (tmp_path/other).write_text("from rc6_iol_observation_custody import inspect_namespace\n")
    assert scan(tmp_path,[other])[0]["reason"]=="RETIRED_NEGATIVE_IDENTITY_REFERENCE"


def test_exact_historical_method_custody_does_not_exempt_its_class(tmp_path):
    from pathlib import Path
    rel="tests/test_retrospective_economic_mode_context.py"
    source=(Path(__file__).resolve().parents[1]/rel).read_bytes()
    target=tmp_path/rel
    target.parent.mkdir()
    target.write_bytes(source)
    assert scan(tmp_path,[rel])==[]
    target.write_bytes(source.replace(b"class ContextTests(unittest.TestCase):",b"class ContextTests(object):",1))
    assert scan(tmp_path,[rel])[0]["reason"]=="RETIRED_NEGATIVE_SCOPE_CHANGED"
    target.write_bytes(source.replace(b"    def test_unknown_mode_not_defaulted(self):",b"    def test_unknown_mode_not_defaulted(self):\n        mode = 'SHADOW'",1))
    assert scan(tmp_path,[rel])[0]["reason"]=="RETIRED_REFERENCE"


def test_historical_economic_alias_is_not_new_runtime_authority(tmp_path):
    rel="active.py"
    (tmp_path/rel).write_text("from rc6_runtime_default_contract import HISTORICAL_ECONOMICS_MODE\n")
    assert scan(tmp_path,[rel])[0]["reason"]=="RETIRED_NEGATIVE_IDENTITY_REFERENCE"


def test_retired_index_specs_and_executor_are_not_live_reader_aliases(tmp_path):
    rel="new_reader.py"
    (tmp_path/rel).write_text("from rc6_sqlite_index_contract import RETIRED_INDEX_SPECS, execute_exact_index_transition\n")
    assert scan(tmp_path,[rel])[0]["reason"]=="RETIRED_NEGATIVE_IDENTITY_REFERENCE"


@pytest.mark.parametrize("relative,function", [
    ("rc6_paper_selector_core.py", "bind_evidence"),
    ("scripts/rc6_sqlite_index_deploy.py", "perform"),
    ("tests/test_rc6_paper_selector_source_isolation.py",
     "test_retired_provider_receipts_cannot_change_native_paper_report"),
])
def test_selector_retired_identity_custody_is_exact_and_not_file_wide(tmp_path, relative, function):
    import ast
    from pathlib import Path
    repo = Path(__file__).resolve().parents[1]
    source = (repo / relative).read_text(encoding="utf-8")
    destination = tmp_path / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(source, encoding="utf-8")
    assert scan(tmp_path, [relative]) == []
    # An unrelated active reference cannot inherit the reviewed negative span.
    destination.write_text(source + "\nactive = 'rc6_shadow_runtime'\n", encoding="utf-8")
    assert any(row["reason"] == "RETIRED_REFERENCE" for row in scan(tmp_path, [relative]))
    # Even a benign edit within the old reviewed negative breaks its byte pin.
    node = next(node for node in ast.parse(source).body
                if isinstance(node, ast.FunctionDef) and node.name == function)
    lines = source.splitlines(keepends=True)
    lines.insert(node.body[0].lineno - 1, "    # not the reviewed source bytes\n")
    destination.write_text("".join(lines), encoding="utf-8")
    assert scan(tmp_path, [relative])

def test_a138_archive_custody_is_exact_path_and_digest(tmp_path):
    rel="tests/fixtures/archive/rc6_a138_host_control_plane_reconciliation_v2.json"
    p=tmp_path/rel; p.parent.mkdir(parents=True); p.write_text("Historical Shadow policy")
    custody={rel:sha256(p.read_bytes()).hexdigest()}
    assert scan(tmp_path,[rel],custody)==[]
    p.write_text("Mutated archive policy")
    assert scan(tmp_path,[rel],custody)[0]["reason"]=="HISTORICAL_CUSTODY_CHANGED"
    with pytest.raises(ValueError,match="CUSTODY_ENTRY_INVALID"):
        scan(tmp_path,[],{rel.replace("rc6_a138","other"):sha256(p.read_bytes()).hexdigest()})


@pytest.mark.parametrize("relative", [
    ".env.example", ".env", "config/.env.production", "runtime.env",
    "worker", "Dockerfile.release", "config/recovered.toml.bak",
])
def test_all_utf8_tracked_config_references_are_denied(tmp_path, relative):
    target = tmp_path / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("OLD_MODE=SHADOW\n")
    assert scan(tmp_path, [relative]) == [
        {"path": relative, "line": 1, "reason": "RETIRED_REFERENCE"}]


def test_active_source_parent_alias_is_not_read(tmp_path):
    outside = tmp_path / "other"
    outside.mkdir()
    (outside / "safe.py").write_text("print('paper')\n")
    (tmp_path / "app").symlink_to(outside, target_is_directory=True)
    assert scan(tmp_path, ["app/safe.py"]) == [
        {"path": "app/safe.py", "line": 0, "reason": "SOURCE_ALIAS"}]


def test_missing_tracked_source_cannot_be_reported_clean(tmp_path):
    assert scan(tmp_path, ["worker.py"]) == [
        {"path": "worker.py", "line": 0, "reason": "TRACKED_SOURCE_MISSING"}]


def test_invalid_source_encoding_is_explicitly_rejected(tmp_path):
    (tmp_path / "config.env").write_bytes(b"MODE=\xff")
    assert scan(tmp_path, ["config.env"]) == [
        {"path": "config.env", "line": 0, "reason": "SOURCE_ENCODING_INVALID"}]


def test_nontext_document_does_not_create_an_executable_exemption(tmp_path):
    (tmp_path / "document.pdf").write_bytes(b"%PDF \xff\x00")
    assert scan(tmp_path, ["document.pdf"]) == [
        {"path": "document.pdf", "line": 0, "reason": "SOURCE_ENCODING_INVALID"}]
    (tmp_path / "document.pdf").write_text("SHADOW_RUNTIME\n")
    assert scan(tmp_path, ["document.pdf"])[0]["reason"] == "RETIRED_REFERENCE"


def test_only_exact_reviewed_binary_evidence_is_accepted(tmp_path):
    rel = "docs/auditoria-rc6/BACKTEST_PAPER_2026-11-24.pdf"
    target = tmp_path / rel
    target.parent.mkdir(parents=True)
    target.write_bytes(b"%PDF \xff\x00")
    custody = {rel: sha256(target.read_bytes()).hexdigest()}
    assert scan(tmp_path, [rel], custody) == []
    target.write_bytes(b"%PDF \xff\x01")
    assert scan(tmp_path, [rel], custody) == [
        {"path": rel, "line": 0, "reason": "HISTORICAL_CUSTODY_CHANGED"}]
    with pytest.raises(ValueError, match="CUSTODY_ENTRY_INVALID"):
        scan(tmp_path, ["app.zip"], {"app.zip": "0" * 64})


def test_historical_role_adapter_custody_is_exact_not_a_file_allowlist(tmp_path):
    from pathlib import Path
    from scripts.rc6_retired_component_guard import denied, negative_scope_custody
    rel = "rc6_family_readiness.py"
    source = (Path(__file__).resolve().parents[1] / rel).read_text(encoding="utf-8")
    reviewed, valid = negative_scope_custody(rel, source)
    lines = source.splitlines(keepends=True)
    assert valid and reviewed
    reviewed_match = next(i for i in reviewed if denied(lines[i - 1]))
    target = tmp_path / rel
    target.write_text(source, encoding="utf-8")
    assert not any(hit["line"] in reviewed for hit in scan(tmp_path, [rel]))
    target.write_text(source + "\n# " + lines[reviewed_match - 1].strip() + "\n", encoding="utf-8")
    assert any(hit["line"] > len(lines) and hit["reason"] == "RETIRED_REFERENCE"
               for hit in scan(tmp_path, [rel]))
    lines[reviewed_match - 1] = lines[reviewed_match - 1].rstrip("\n") + " # unreviewed change\n"
    target.write_text("".join(lines), encoding="utf-8")
    assert any(hit["reason"] == "RETIRED_NEGATIVE_SCOPE_CHANGED" for hit in scan(tmp_path, [rel]))
