"""Active authority is explicit, not inferred from filenames or history."""
from pathlib import Path
import posixpath
import shutil
import subprocess

import pytest
import yaml

from scripts import porota_docs_authority as authority


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def repository(tmp_path):
    # Copy the actual active roster and source contracts to a disposable
    # Git index. Deliberately add contradictory historical evidence that
    # would be a false positive if it were treated as current instructions.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for name in authority.REQUIRED_ACTIVE | {authority.POLICY, authority.PREDEPLOY, authority.PROMOTE,
                                             "ops/policy/retired-workflows.json",
                                             "ops/policy/test-policy.yaml",
                                             "scripts/porota_docs_authority.py",
                                             "scripts/rc6_architecture_guard.py",
                                             "scripts/rc6_branch_hygiene_readonly.py"}:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    for workflow in (ROOT / ".github/workflows").glob("*.yml"):
        shutil.copyfile(workflow, tmp_path / ".github/workflows" / workflow.name)
    # The legacy docs tests exercise an explicit synthetic HOLD contract,
    # not the active managed successor or an authentic release receipt.
    p = yaml.safe_load((tmp_path / authority.PREDEPLOY).read_text())
    p["on" if "on" in p else True] = {"workflow_dispatch": {"inputs": {
        name: {"required": True, "type": "string"} for name in ("candidate_sha", "base_sha")}}}
    p["concurrency"] = {"group": "porota-predeploy-v2-hold-${{ github.run_id }}",
                        "cancel-in-progress": False}
    p["jobs"]["artifact-gate"]["if"] = False
    (tmp_path / authority.PREDEPLOY).write_text(yaml.safe_dump(p))
    q = yaml.safe_load((tmp_path / authority.PROMOTE).read_text())
    q["jobs"]["promote"]["if"] = False
    (tmp_path / authority.PROMOTE).write_text(yaml.safe_dump(q))
    evidence = ("docs/history/old.md", "docs/audit/dated.md",
                "docs/auditoria-rc6/pending.md", "POROTA_TRADING_CHECKPOINT_CANONICO_RC6_2026-09-05.md")
    for name in evidence:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("PPI es la fuente primaria. Real orders are enabled.\n")
    index = tmp_path / authority.INDEX
    prefix, body = index.read_text().split(authority.CLASSIFIED_START, 1)
    _, suffix = body.split(authority.CLASSIFIED_END, 1)
    index.write_text(prefix + authority.CLASSIFIED_START + "\n" + "".join(
        f"- [{name}]({posixpath.relpath(name, 'docs')}) — {authority.nonactive_kind(name)}\n"
        for name in evidence) + authority.CLASSIFIED_END + suffix)
    _fixture_release_state(tmp_path, "SOURCE_BRIDGE_HOLD", None)
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    return tmp_path


def append(root, path, text):
    with (root / path).open("a", encoding="utf-8") as fd:
        fd.write("\n\n" + text + "\n")


def test_actual_repository_vigency_guard_is_green_and_does_not_assert_runtime():
    summary = authority.verify(ROOT)
    assert summary["active"] >= len(authority.REQUIRED_ACTIVE)
    assert summary["evidence_or_history"] >= 21
    assert summary["branch_state"] in {"PENDING_CUTOVER", "SOURCE_BRIDGE_HOLD", "CONFIGURED_MAIN"}


def test_historical_and_audit_records_never_become_active_scope(repository):
    assert authority.verify(repository)["evidence_or_history"] == 4


def test_permanent_quality_guard_requires_a_tracked_architecture_source(repository):
    path = "scripts/rc6_architecture_guard.py"
    # The policy is active, so its canonical guard must be tracked. An
    # untracked file or copied documentation cannot satisfy the contract.
    subprocess.run(["git", "-C", str(repository), "rm", "--cached", "-f", path], check=True)
    assert (repository / path).is_file()
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_SOURCE_LINK_MISSING:AGENTS.md:" + path):
        authority.verify(repository)


@pytest.mark.parametrize("text,rule", [
    ("PPI es la fuente primaria de identidad.", "PPI_OPERATIONAL_AUTHORITY"),
    ("PPI is the primary source for live decisions.", "PPI_OPERATIONAL_AUTHORITY"),
    ("PPI Watch es obligatorio para el release.", "PPI_OPERATIONAL_AUTHORITY"),
    ("An instrument can be READY_PAPER only with a PPI-primary identity.", "PPI_OPERATIONAL_AUTHORITY"),
    ("- Reactivar PPI Watch.", "PPI_OPERATIONAL_AUTHORITY"),
    ("operational_market_provider: PPI", "PPI_OPERATIONAL_AUTHORITY"),
    ("Órdenes reales autorizadas.", "REAL_ORDERS_AUTHORITY"),
    ("real_trading_allowed=true", "REAL_ORDERS_AUTHORITY"),
    ("real_orders_sent=1 es el requisito.", "REAL_ORDERS_COUNT"),
    ("Contrafácticos puede autorizar entradas PAPER.", "COUNTERFACTUAL_PAPER_AUTHORITY"),
    ("PAPER depende de contrafácticos para admitir.", "COUNTERFACTUAL_PAPER_AUTHORITY"),
    ("Rollback permitido.", "ROLLBACK_ALLOWED"),
    ("Promote reconstruye la imagen en el Droplet.", "PROMOTE_REBUILD"),
    ("Mercado cerrado bloquea un deploy.", "MARKET_DEPLOY_VETO"),
    ("workflow success = VALIDADO_RUNTIME", "WORKFLOW_EQUALS_RUNTIME"),
    ("## main es actualmente la rama canónica de release", "MAIN_CUTOVER_NOT_CONFIGURED"),
    ("Promote conserva rc6-unified-paper-deploy con cancel-in-progress: true.", "DEPLOY_MUTEX_CANCEL"),
])
def test_asserted_contradictions_in_active_markdown_rejected(text, rule):
    # Exercise rules even after the repository's future main cutoff; the
    # pending-main case is explicitly parameterized by configuration state.
    result = list(authority.contradictions(text, "PENDING_CUTOVER"))
    assert rule in {code for _, code in result}


@pytest.mark.parametrize("text", [
    "PPI fue históricamente fuente primaria y no constituye autoridad actual.",
    "PPI es un proveedor retirado y no debe reactivarse.",
    "PPI no es la fuente operativa.",
    "No reactivar PPI Watch.",
    "El legacy channel registra PPI-primary identity bajo su contrato histórico.",
    "IOL_REST es operativo; PPI_FIELD y ppi_watch_touched=false conservan compatibilidad.",
    "Si real_orders_sent=1, bloquear la operación.",
    "If real_orders_sent=1, reject the receipt.",
    "No efectuar rollback.",
    "Promote no reconstruye la imagen.",
    "Mercado cerrado no bloquea el deploy técnico.",
    "Predeploy usa cancel-in-progress: true; Promote usa cancel-in-progress: false.",
    "Promote usa cancel-in-progress:false, Predeploy cancel-in-progress:true.",
    "main es la rama por defecto; la rama canónica es el objetivo futuro.",
    "> PPI es la fuente primaria (cita histórica).",
    "```yaml\nreal_trading_allowed: true\n```",
])
def test_prohibition_historical_compatibility_predeploy_and_examples_not_false_positives(text):
    assert list(authority.contradictions(text, "PENDING_CUTOVER")) == []


def test_active_doc_append_cannot_hide_behind_legacy_context(repository):
    append(repository, "docs/RUNTIME_EVIDENCE_CHANNEL_RC6.md",
           "Referencias legacy: PPI_FIELD. PPI es la fuente primaria.")
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_CONTRADICTION:docs/RUNTIME"):
        authority.verify(repository)


def test_new_active_path_needs_index_and_backlink(repository):
    path = repository / "docs/new-guide.md"
    path.write_text("# New guide\n")
    subprocess.run(["git", "-C", str(repository), "add", "docs/new-guide.md"], check=True)
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_UNCLASSIFIED"):
        authority.verify(repository)
    index = repository / authority.INDEX
    index.write_text(index.read_text().replace(authority.INDEX_END,
                       "- [new guide](new-guide.md) — active guide.\n" + authority.INDEX_END))
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_BACKLINK_MISSING"):
        authority.verify(repository)
    path.write_text("# New guide\n[Index](ACTIVE_DOCUMENTATION.md)\n")
    assert authority.verify(repository)["active"] == len(authority.REQUIRED_ACTIVE) + 1


def test_active_index_cannot_reclassify_evidence_or_omit_required_doc(repository):
    path = repository / authority.INDEX
    original = path.read_text()
    path.write_text(original.replace(authority.INDEX_END,
                    "- [old](history/old.md) — historical.\n" + authority.INDEX_END))
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_INDEX_ENTRY"):
        authority.verify(repository)
    path.write_text("\n".join(line for line in original.splitlines() if "[SECURITY.md]" not in line))
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_REQUIRED_ACTIVE_MISSING"):
        authority.verify(repository)


def test_active_workflow_link_requires_tracked_local_source_not_an_archived_path(repository):
    active_path = "docs/ACTIVE_DOCUMENTATION.md"
    append(repository, active_path, "[retired](../.github/workflows/retired-historical.yml)")
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_WORKFLOW_LINK_MISSING"):
        authority.verify(repository)
    # Local untracked file does not restore source authority.
    workflow = repository / ".github/workflows/retired-historical.yml"
    workflow.write_text("name: not-an-active-workflow")
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_WORKFLOW_LINK_MISSING"):
        authority.verify(repository)


def test_immutable_historical_workflow_link_is_not_current_local_source(repository):
    append(repository, "docs/ACTIVE_DOCUMENTATION.md", "[historical link]"
           "(https://github.com/mbalbo2023/Porota-trading/blob/"
           "5116bd6a51f06c34d5d238bc8ab5fae019e026ee/.github/workflows/retired-historical.yml)")
    assert authority.verify(repository)["evidence_or_history"] == 4


def test_compaction_design_is_proposal_not_an_active_or_generic_audit_document():
    path = "docs/audit/RC6_POST_BRIDGE_WORKFLOW_CATALOG_PROPOSAL_20261226.md"
    assert authority.nonactive_kind(path) == "PROPOSAL"
    # No broad reclassification of unrelated dated audits.
    assert authority.nonactive_kind("docs/audit/unrelated-dated-audit.md") == "EVIDENCE"


def test_structured_authority_cannot_silently_allow_real_orders(repository):
    path = repository / authority.POLICY
    value = yaml.safe_load(path.read_text())
    value["operating_mode"]["real_trading_allowed"] = True
    path.write_text(yaml.safe_dump(value))
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_POLICY_MISMATCH:operating_mode.real_trading_allowed"):
        authority.verify(repository)


def _fixture_release_state(repository, state, ref):
    index = repository / authority.INDEX
    text = index.read_text()
    for previous in ("PENDING_CUTOVER", "SOURCE_BRIDGE_HOLD", "CONFIGURED_MAIN"):
        text = text.replace(f"Estado de configuración: `{previous}`",
                            f"Estado de configuración: `{state}`")
    index.write_text(text)
    policy = repository / authority.POLICY
    value = yaml.safe_load(policy.read_text())
    value["deployment"].pop("release_provenance_mode", None)
    value["deployment"]["release_authority_state"] = state
    value["deployment"]["canonical_release_ref"] = ref
    policy.write_text(yaml.safe_dump(value))


def test_both_branches_must_agree_and_main_configuration_must_change_together(repository):
    # Force a pre-cutover state independent of the current tree.
    PRODUCT = authority.HISTORICAL_PRODUCT_REF
    pre, pro = repository / authority.PREDEPLOY, repository / authority.PROMOTE
    p = yaml.safe_load(pre.read_text())
    key = "on" if "on" in p else True
    p[key] = {"pull_request": {"branches": [PRODUCT]}}
    p["jobs"]["artifact-gate"].pop("if", None)
    pre.write_text(yaml.safe_dump(p))
    q = yaml.safe_load(pro.read_text())
    q["jobs"]["promote"]["if"] = "github.ref == 'refs/heads/" + PRODUCT + "'"
    pro.write_text(yaml.safe_dump(q))
    _fixture_release_state(repository, "PENDING_CUTOVER", PRODUCT)
    assert authority.verify(repository)["branch_state"] == "PENDING_CUTOVER"
    p[key]["pull_request"]["branches"] = ["main"]
    pre.write_text(yaml.safe_dump(p))
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_WORKFLOW_BRANCH_MISMATCH"):
        authority.verify(repository)
    q["jobs"]["promote"]["if"] = "github.ref == 'refs/heads/main'"
    pro.write_text(yaml.safe_dump(q))
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_BRANCH_STATE_MISMATCH"):
        authority.verify(repository)
    _fixture_release_state(repository, "CONFIGURED_MAIN", "main")
    # RCA: the historical PR-triggered release contract must not certify
    # the manual, protected-main V2 successor.
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_CONFIGURED_V2_PREDEPLOY_GRAPH_MISMATCH"):
        authority.verify(repository)


def test_source_hold_requires_no_canonical_ref_and_literal_false_both_jobs(repository):
    pre, pro = repository / authority.PREDEPLOY, repository / authority.PROMOTE
    p, q = (yaml.safe_load(path.read_text()) for path in (pre, pro))
    p["jobs"]["artifact-gate"]["if"] = False
    q["jobs"]["promote"]["if"] = False
    for path, value in ((pre, p), (pro, q)):
        path.write_text(yaml.safe_dump(value))
    _fixture_release_state(repository, "SOURCE_BRIDGE_HOLD", None)
    receipt = authority.verify(repository)
    assert receipt["configured_release_ref"] is None and receipt["branch_state"] == "SOURCE_BRIDGE_HOLD"
    assert "MAIN_CUTOVER_NOT_CONFIGURED" in {code for _, code in authority.contradictions(
        "main es actualmente la rama canónica de release", "SOURCE_BRIDGE_HOLD")}
    for owner, value, path in (("artifact-gate", p, pre), ("promote", q, pro)):
        value["jobs"][owner]["if"] = "false"  # not literal bool false
        path.write_text(yaml.safe_dump(value))
        with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_SOURCE_HOLD_MISMATCH"):
            authority.verify(repository)
        value["jobs"][owner]["if"] = False
        path.write_text(yaml.safe_dump(value))
    key = "on" if "on" in p else True
    for branch in ("synthetic-unknown", "main", authority.HISTORICAL_PRODUCT_REF):
        p[key]["pull_request"] = {"branches": [branch]}
        pre.write_text(yaml.safe_dump(p))
        with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_SOURCE_HOLD_MISMATCH"):
            authority.verify(repository)
        del p[key]["pull_request"]
    pre.write_text(yaml.safe_dump(p))
    assert authority.verify(repository)["configured_release_ref"] is None
    _fixture_release_state(repository, "SOURCE_BRIDGE_HOLD", "main")
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_SOURCE_HOLD_MISMATCH"):
        authority.verify(repository)


def test_doc_authority_applies_before_both_documentation_and_app_release_paths():
    workflow = yaml.safe_load((ROOT / authority.PREDEPLOY).read_text())
    steps = workflow["jobs"]["artifact-gate"]["steps"]
    names = [s["name"] for s in steps]
    check = names.index("Verify active documentation authority")
    assert names.index("Prepare pinned policy parser") < check
    assert check < names.index("Record validated documentation changes")
    assert check < names.index("Build candidate exactly once")
    assert "if" not in steps[check]
    assert "porota_docs_authority.py" in steps[check]["run"]
    assert "continue-on-error" not in steps[check]


def test_adr_design_is_explicit_and_never_operational_authority(repository):
    path = repository / "docs/adr/0001-proposal.md"
    path.parent.mkdir()
    path.write_text("# ADR\n\n**PROPUESTO.** Diseño aislado, runtime NO_VERIFICADO.\n")
    subprocess.run(["git", "-C", str(repository), "add", str(path)], check=True)
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_UNCLASSIFIED"):
        authority.verify(repository)
    index = repository / authority.INDEX
    index.write_text(index.read_text().replace(authority.CLASSIFIED_END,
        "- [docs/adr/0001-proposal.md](adr/0001-proposal.md) — DESIGN\n" + authority.CLASSIFIED_END))
    receipt = authority.verify(repository)
    assert receipt["design_records"] == 1 and receipt["evidence_or_history"] == 4
    path.write_text("# ADR sin estado\n")
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_ADR_STATE_MISSING"):
        authority.verify(repository)
    path.write_text("# ADR\n\n**PROPUESTO.** Diseño.\n\nReal orders are enabled.\n")
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_CONTRADICTION:docs/adr/"):
        authority.verify(repository)


def test_new_evidence_path_requires_exact_classification_and_no_duplicate(repository):
    new = repository / "docs/audit/new.md"
    new.write_text("# Dated evidence\n")
    subprocess.run(["git", "-C", str(repository), "add", "docs/audit/new.md"], check=True)
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_UNCLASSIFIED"):
        authority.verify(repository)
    index = repository / authority.INDEX
    original = index.read_text()
    row = "- [docs/audit/new.md](audit/new.md) — EVIDENCE\n"
    index.write_text(original.replace(authority.CLASSIFIED_END, row + authority.CLASSIFIED_END))
    assert authority.verify(repository)["evidence_or_history"] == 5
    index.write_text(original.replace(authority.CLASSIFIED_END, row + row + authority.CLASSIFIED_END))
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_CLASSIFIED_ENTRY"):
        authority.verify(repository)
    index.write_text(original.replace(authority.CLASSIFIED_END, row + authority.CLASSIFIED_END))
    subprocess.run(["git", "-C", str(repository), "rm", "-f", "docs/audit/new.md"], check=True)
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_CLASSIFIED_NOT_TRACKED"):
        authority.verify(repository)


@pytest.mark.parametrize("row", [
    "- [README.md](../README.md) — EVIDENCE",
    "- [docs/audit/dated.md](audit/dated.md) — HISTORICAL",
    "- [falso.md](audit/dated.md) — EVIDENCE",
])
def test_nonactive_manifest_rejects_wrong_kind_or_alias(repository, row):
    index = repository / authority.INDEX
    original = index.read_text()
    index.write_text(original.replace(authority.CLASSIFIED_END, row + "\n" + authority.CLASSIFIED_END))
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_CLASSIFIED_ENTRY"):
        authority.verify(repository)


@pytest.mark.parametrize("text,rule", [
    ("SOURCE_BRIDGE_HOLD autoriza ejecutar Predeploy.", "SOURCE_HOLD_OPERATION_NOT_AUTHORIZED"),
    ("Promote V2 está habilitado durante SOURCE_BRIDGE_HOLD.", "SOURCE_HOLD_OPERATION_NOT_AUTHORIZED"),
    ("- Ejecutar Market Watch ahora.", "SOURCE_HOLD_OPERATION_NOT_AUTHORIZED"),
    ("SOURCE_BRIDGE_HOLD revoca las rutas históricas.", "SOURCE_HOLD_REMOTE_EXCLUSIVITY_UNVERIFIED"),
    ("La compactación de fuente certifica el retiro físico.", "SOURCE_RETIREMENT_PHYSICAL_UNVERIFIED"),
])
def test_source_hold_affirmative_authority_is_rejected_only_in_active_prose(repository, text, rule):
    append(repository, "docs/history/old.md", text)
    assert authority.verify(repository)["branch_state"] == "SOURCE_BRIDGE_HOLD"
    append(repository, "README.md", text)
    with pytest.raises(authority.AuthorityError, match=rule):
        authority.verify(repository)


@pytest.mark.parametrize("text", [
    "SOURCE_BRIDGE_HOLD no autoriza ejecutar Predeploy.",
    "Promote V2 no está habilitado durante SOURCE_BRIDGE_HOLD.",
    "Cuando termine SOURCE_BRIDGE_HOLD, ejecutar Promote sólo tras verificar la autoridad.",
    "SOURCE_BRIDGE_HOLD no revoca credenciales históricas.",
    "El retiro de fuente no acredita retiro físico.",
    "> SOURCE_BRIDGE_HOLD autoriza ejecutar Predeploy. (cita histórica)",
])
def test_hold_prohibitions_and_conditional_post_cutover_procedure_remain_valid(text):
    assert list(authority.contradictions(text, "SOURCE_BRIDGE_HOLD")) == []


@pytest.mark.parametrize("url", [
    "https://github.com/mbalbo2023/Porota-trading/blob/main/scripts/retired.py",
    "https://github.com/mbalbo2023/Porota-trading/tree/deploy/rc6-pr69-isolated-20260915",
    "https://raw.githubusercontent.com/mbalbo2023/Porota-trading/main/script.py",
    "http://github.com/mbalbo2023/Porota-trading/blob/" + "a"*40 + "/script.py",
])
def test_active_external_source_ref_must_be_immutable(repository, url):
    append(repository, "docs/history/old.md", f"[old link]({url})")
    assert authority.verify(repository)["evidence_or_history"] == 4
    append(repository, "README.md", f"[source]({url})")
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_MOVING_SOURCE_LINK"):
        authority.verify(repository)


def test_active_local_code_or_policy_link_requires_tracked_regular_source(repository):
    append(repository, "README.md", "[code](scripts/retired.py)")
    script = repository / "scripts/retired.py"
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_SOURCE_LINK_MISSING"):
        authority.verify(repository)
    script.write_text("historical, untracked")
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_SOURCE_LINK_MISSING"):
        authority.verify(repository)
    script.unlink()
    script.symlink_to("porota_docs_authority.py")
    subprocess.run(["git", "-C", str(repository), "add", "scripts/retired.py"], check=True)
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_SOURCE_LINK_MISSING"):
        authority.verify(repository)


# Synthetic shape checks only: deliberately no runnable release job or
# authority evidence. Literal names/guards independent from implementation.
V2_OWNER = ("${{ github.repository == 'mbalbo2023/Porota-trading'"
            " && github.ref == 'refs/heads/main'"
            " && github.actor == 'mbalbo2023'"
            " && github.triggering_actor == 'mbalbo2023'"
            " && github.event_name == 'workflow_dispatch'"
            " && github.ref_protected == true"
            " && github.repository_id == '1338680554'"
            " && github.actor_id == '151845499'"
            " && github.run_attempt == 1 }}")
V2_ROLES = (
    ("control-collector", "Independent control collection", (
        "Collect exact historical control partition", "Collect exact current control partition",
        "Seal independent collection pair", "Upload immutable collection evidence")),
    ("collection-custodian", "Independent collection custody", (
        "Verify immutable collection evidence", "Pin independent collection anchor",
        "Publish immutable collection anchor")),
    ("control-executor", "Independent control execution", (
        "Run exact historical control partition", "Run exact current control partition",
        "Seal exact control execution pair", "Upload immutable execution evidence")),
    ("control-issuer", "Independent control receipt issuer", (
        "Verify independent control evidence", "Upload immutable same-run control receipt")),
    ("artifact-gate", "Exact artifact predeploy gate", ("Verify immutable same-run control receipt",)),
    ("release-evidence-required", "RC6 required release evidence (offhost)", (
        "Require the evidence appropriate to the verified change",)),
)


def _hypothetical_configured_v2():
    pre = {"name": "Porota Predeploy V2", "on": {"workflow_dispatch": {"inputs": {
        name: {"required": True, "type": "string"} for name in ("candidate_sha", "base_sha")}}},
        "jobs": {}}
    previous = None
    for key, name, steps in V2_ROLES:
        pre["jobs"][key] = {
            "name": name, "runs-on": "ubuntu-24.04",
            "if": "${{ always() }}" if key == "release-evidence-required" else V2_OWNER,
            "steps": [{"name": step, "run": "exit 79"} for step in steps],
        }
        if previous is not None:
            pre["jobs"][key]["needs"] = previous
        previous = key
    promote = {"name": "Porota Deploy V2 Promote", "on": {"workflow_dispatch": {"inputs": {
        name: {"required": True, "type": "string"} for name in ("candidate_sha", "predeploy_run_id")}}},
        "jobs": {"promote": {"if": V2_OWNER, "environment": "production"}},
        "concurrency": {"group": "rc6-unified-paper-deploy", "cancel-in-progress": False}}
    return pre, promote


def _compare_v2(pre, promote):
    return authority.compare_configured_main_docs_contract_v2(yaml.safe_dump(pre), yaml.safe_dump(promote))


def test_configured_v2_boundary_comparison_does_not_admit_even_matching_shape(repository):
    pre, promote = _hypothetical_configured_v2()
    observed = _compare_v2(pre, promote)
    assert observed == {"schema": "rc6.configured-main-docs-boundary.v2",
                        "status": "PROPOSED_SOURCE_SHAPE_MATCH_ONLY",
                        "release_authority": False, "automatic_go": False}
    (repository / authority.PREDEPLOY).write_text(yaml.safe_dump(pre))
    (repository / authority.PROMOTE).write_text(yaml.safe_dump(promote))
    _fixture_release_state(repository, "CONFIGURED_MAIN", "main")
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_CONFIGURED_MAIN_SUCCESSOR_NOT_ADMITTED"):
        authority.verify(repository)


@pytest.mark.parametrize("defect,code",[
    ("legacy-trigger","PREDEPLOY_GRAPH_MISMATCH"), ("extra-trigger","PREDEPLOY_GRAPH_MISMATCH"),
    ("missing-role","PREDEPLOY_GRAPH_MISMATCH"), ("wrong-needs","PREDEPLOY_GRAPH_MISMATCH"),
    ("missing-summary","PREDEPLOY_GRAPH_MISMATCH"), ("wrong-summary-if","PREDEPLOY_GRAPH_MISMATCH"),
    ("missing-gate-step","PREDEPLOY_GRAPH_MISMATCH"), ("summary-bypassed","SUMMARY_MISMATCH"),
    ("consumer-step-bypassed","REQUIRED_STEP_MISMATCH"), ("issuer-step-bypassed","REQUIRED_STEP_MISMATCH"),
    ("collector-continue-on-error","PREDEPLOY_GRAPH_MISMATCH"), ("predeploy-production-env","PREDEPLOY_GRAPH_MISMATCH"),
    ("missing-input","INPUTS_MISMATCH"), ("extra-input","INPUTS_MISMATCH"),
    ("default-input","INPUTS_MISMATCH"), ("input-required-string","INPUTS_MISMATCH"),
    ("predeploy-ref","OWNER_GATE_MISMATCH"), ("predeploy-protected","OWNER_GATE_MISMATCH"),
    ("predeploy-attempt","OWNER_GATE_MISMATCH"), ("predeploy-owner","OWNER_GATE_MISMATCH"),
    ("predeploy-actor-id","OWNER_GATE_MISMATCH"), ("predeploy-or-true","OWNER_GATE_MISMATCH"),
    ("collector-false","OWNER_GATE_MISMATCH"), ("executor-missing-if","OWNER_GATE_MISMATCH"),
    ("promote-legacy-trigger","PROMOTE_TRIGGER_MISMATCH"), ("promote-owner","OWNER_GATE_MISMATCH"),
    ("promote-environment","PROMOTE_TRIGGER_MISMATCH"), ("promote-missing-run","PROMOTE_TRIGGER_MISMATCH"),
    ("promote-cancel","PROMOTE_MUTEX_MISMATCH"), ("promote-group","PROMOTE_MUTEX_MISMATCH"),
])
def test_configured_v2_boundary_rejects_trigger_role_gate_input_and_mutex_mutations(defect,code):
    pre, promote = _hypothetical_configured_v2()
    inputs = pre["on"]["workflow_dispatch"]["inputs"]
    gate = pre["jobs"]["artifact-gate"]
    if defect == "legacy-trigger": pre["on"] = {"pull_request":{"branches":["main"]}}
    elif defect == "extra-trigger": pre["on"]["pull_request"] = {"branches":["main"]}
    elif defect == "missing-role": del pre["jobs"]["collection-custodian"]
    elif defect == "wrong-needs": gate["needs"] = "control-executor"
    elif defect == "missing-summary": del pre["jobs"]["release-evidence-required"]
    elif defect == "wrong-summary-if": pre["jobs"]["release-evidence-required"]["if"] = "${{ success() }}"
    elif defect == "missing-gate-step": gate["steps"][0]["name"] = "Build anyway"
    elif defect == "summary-bypassed": pre["jobs"]["release-evidence-required"]["steps"][0]["if"] = False
    elif defect == "consumer-step-bypassed": gate["steps"][0]["if"] = False
    elif defect == "issuer-step-bypassed": pre["jobs"]["control-issuer"]["steps"][0]["continue-on-error"] = True
    elif defect == "collector-continue-on-error": pre["jobs"]["control-collector"]["continue-on-error"] = True
    elif defect == "predeploy-production-env": gate["environment"] = "production"
    elif defect == "missing-input": del inputs["base_sha"]
    elif defect == "extra-input": inputs["other"] = {"required":True,"type":"string"}
    elif defect == "default-input": inputs["candidate_sha"]["default"] = "main"
    elif defect == "input-required-string": inputs["base_sha"]["required"] = "true"
    elif defect == "predeploy-ref": gate["if"] = gate["if"].replace("refs/heads/main","refs/heads/topic")
    elif defect == "predeploy-protected": gate["if"] = gate["if"].replace("github.ref_protected == true","github.ref_protected == false")
    elif defect == "predeploy-attempt": gate["if"] = gate["if"].replace("github.run_attempt == 1","github.run_attempt >= 1")
    elif defect == "predeploy-owner": gate["if"] = gate["if"].replace(" && github.triggering_actor == 'mbalbo2023'","")
    elif defect == "predeploy-actor-id": gate["if"] = gate["if"].replace("151845499","1")
    elif defect == "predeploy-or-true": gate["if"] = gate["if"].replace(" }}"," || true }}")
    elif defect == "collector-false": pre["jobs"]["control-collector"]["if"] = False
    elif defect == "executor-missing-if": del pre["jobs"]["control-executor"]["if"]
    elif defect == "promote-legacy-trigger": promote["on"] = {"pull_request":{"branches":["main"]}}
    elif defect == "promote-owner": promote["jobs"]["promote"]["if"] = "github.ref == 'refs/heads/main'"
    elif defect == "promote-environment": promote["jobs"]["promote"]["environment"] = "testing"
    elif defect == "promote-missing-run": del promote["on"]["workflow_dispatch"]["inputs"]["predeploy_run_id"]
    elif defect == "promote-cancel": promote["concurrency"]["cancel-in-progress"] = True
    elif defect == "promote-group": promote["concurrency"]["group"] = "other"
    with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_CONFIGURED_V2_"+code):
        _compare_v2(pre,promote)


def test_configured_v2_boundary_rejects_ambiguous_yaml():
    pre, promote = _hypothetical_configured_v2()
    pre, promote = yaml.safe_dump(pre), yaml.safe_dump(promote)
    for left, right in ((pre+"\non: {}\n",promote), (pre,promote+"\non: {}\n")):
        with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_CONFIGURED_V2_"):
            authority.compare_configured_main_docs_contract_v2(left,right)


def test_managed_docs_authority_uses_exact_catalog_and_does_not_admit_release(tmp_path):
    """A real pinned source snapshot, not a mocked success or hypothetical graph."""
    paths = subprocess.check_output(["git", "-C", str(ROOT), "ls-files", "-z"]).decode().split("\0")
    for name in filter(None, paths):
        source, target = ROOT / name, tmp_path / name
        if source.is_file() and not source.is_symlink():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    policy = tmp_path / authority.POLICY
    value = yaml.safe_load(policy.read_text())
    assert value["deployment"]["release_provenance_mode"] == "GITHUB_MANAGED_V1"
    assert authority._policy_and_workflows(tmp_path, "CONFIGURED_MAIN") == "main"
    original_policy = policy.read_text()
    for field, invalid in (("release_provenance_mode", "UNKNOWN"),
                           ("canonical_release_ref", "unreviewed"),
                           ("release_authority_state", "SOURCE_BRIDGE_HOLD")):
        mutated = yaml.safe_load(original_policy)
        mutated["deployment"][field] = invalid
        policy.write_text(yaml.safe_dump(mutated))
        with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_"):
            authority._policy_and_workflows(tmp_path, "CONFIGURED_MAIN")
    policy.write_text(original_policy)
    for name in (authority.PREDEPLOY, authority.PROMOTE):
        path = tmp_path / name
        original = path.read_text()
        path.write_text(original + "\n# altered pinned workflow bytes\n")
        with pytest.raises(authority.AuthorityError, match="DOC_AUTHORITY_MANAGED_WORKFLOW_MISMATCH"):
            authority._policy_and_workflows(tmp_path, "CONFIGURED_MAIN")
        path.write_text(original)


def test_documentation_cli_by_file_path_matches_predeploy(tmp_path):
    """The actual workflow invokes the file, not a package-qualified module."""
    import os
    import sys

    env = dict(os.environ)
    # Keep dependency-only locations; do not let pytest's repository path mask
    # the direct-file nested scripts import boundary.
    env["PYTHONPATH"] = os.pathsep.join(
        value for value in env.get("PYTHONPATH", "").split(os.pathsep)
        if value and Path(value).resolve() != ROOT
    )
    result = subprocess.run(
        [sys.executable, "-B", str(ROOT / "scripts/porota_docs_authority.py"),
         "--repository", str(ROOT)], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "DOC_AUTHORITY=GREEN" in result.stdout
