#!/usr/bin/env python3
"""Bounded documentation-authority checks for the tracked RC6 source tree.

Not a semantic proof or runtime gate: review prose, use policy/workflow
authority and verify actual GitHub/host evidence in its own scope.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import sys
import unicodedata

import yaml

if __package__:
    from . import rc6_workflow_authority_guard as workflow_authority
    from .rc6_workflow_authority_guard import require_hold_predeploy, WorkflowAuthorityRed
else:
    # Predeploy invokes this script by path. The delegated catalog verifier
    # also imports package-qualified peers: bind imports to our own source
    # checkout, not cwd or an ambient scripts package.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts import rc6_workflow_authority_guard as workflow_authority
    from scripts.rc6_workflow_authority_guard import require_hold_predeploy, WorkflowAuthorityRed


INDEX = "docs/ACTIVE_DOCUMENTATION.md"
REQUIRED_ACTIVE = frozenset({INDEX, "README.md", "AGENTS.md", "SECURITY.md",
                             "docs/RUNBOOK.md", "docs/HF6_CONTRACT_EVIDENCE_POLICY.md",
                             "docs/RUNTIME_EVIDENCE_CHANNEL_RC6.md", ".github/pull_request_template.md"})
HISTORY_FILES = frozenset({
    "POROTA_TRADING_CHECKPOINT_CANONICO_RC6_2026-09-05.md",
    "docs/RC6_HANDOFF_2026-11-19.md", "docs/RC6_20261119_GATEWAY_RELEASE_BLOCKERS_HANDOFF.md",
    "docs/auditoria-rc6/HANDOFF.md", "docs/auditoria-rc6/TIMERS.md",
})
NONACTIVE_EXACT = {
    "docs/auditoria-rc6/RCA_Y_LECCIONES.md": "LEARNING_INDEX",
    "docs/auditoria-rc6/README.md": "EVIDENCE_INDEX",
    "docs/history/README.md": "HISTORY_INDEX",
    "docs/ops/RC6_MAIN_BRIDGE_SOURCE_ONLY_PROPOSAL_20261226.md": "PROPOSAL",
    "docs/audit/RC6_POST_BRIDGE_WORKFLOW_CATALOG_PROPOSAL_20261226.md": "PROPOSAL",
}
DESIGN_PREFIX = "docs/adr/"
EVIDENCE_PREFIXES = ("docs/audit/", "docs/auditoria-rc6/", "docs/history/",
                     "docs/evidence/", "docs/releases/")
POLICY = "ops/policy/porota-policy.yaml"
PREDEPLOY = ".github/workflows/porota-predeploy-v2.yml"
PROMOTE = ".github/workflows/porota-deploy-v2-promote-production.yml"
HISTORICAL_PRODUCT_REF = "deploy/rc6-pr69-isolated-20260915"
MAX_MARKDOWN = 512 * 1024
MAX_INDEX = 64 * 1024
INDEX_START = "<!-- porota:active-documents:start -->"
INDEX_END = "<!-- porota:active-documents:end -->"
CLASSIFIED_START = "<!-- porota:classified-documents:start -->"
CLASSIFIED_END = "<!-- porota:classified-documents:end -->"

# Contract facts, not a snapshot of the current runtime. The structured policy
# is authoritative and this guard detects contradictions with immutable safety
# boundaries rather than deriving permissions from Markdown.
POLICY_REQUIRED = {
    ("operating_mode", "required_mode"): "PRODUCTION_PAPER",
    ("operating_mode", "execution_mode"): "SIMULATION",
    ("operating_mode", "auxiliary_execution_engine_allowed"): False,
    ("operating_mode", "counterfactual_schedule"): "POSTCLOSE_ONLY",
    ("operating_mode", "real_trading_allowed"): False,
    ("operating_mode", "real_orders_sent_required"): 0,
    ("paper_admission_governance", "real_order_routes_must_remain_blocked"): True,
    ("deployment", "operational_market_provider"): "IOL_REST",
    ("deployment", "retired_market_provider_routes_allowed"): False,
    ("deployment", "historical_provenance_is_operational_authority"): False,
    ("deployment", "paper_instrument_readiness_on_source_failure"): "FAIL_CLOSED",
    ("deployment", "strategy"): "FIX_FORWARD_ONLY",
    ("deployment", "rollback_allowed"): False,
    ("deployment", "build_once_required"): True,
    ("deployment", "exact_artifact_promotion_required"): True,
    ("deployment", "canonical_predeploy_workflow"): PREDEPLOY,
    ("deployment", "canonical_deploy_workflow"): PROMOTE,
    ("deployment", "concurrency_group"): "rc6-unified-paper-deploy",
    ("deployment", "cancel_in_progress"): False,
    ("deployment", "external_market_source_connectivity_veto_allowed"): False,
    ("deployment", "external_market_source_freshness_veto_allowed"): False,
    ("deployment", "offhours_weekends_holidays_are_deploy_veto"): False,
    ("predeploy_gates", "docs_only_build_allowed"): False,
    ("predeploy_gates", "docs_only_deploy_allowed"): False,
    ("predeploy_gates", "code_and_functional_tests_same_image"): True,
    ("promotion", "post_start_health_required"): True,
    ("promotion", "partial_promotion_success_allowed"): False,
    ("promotion", "future_container_required_in_preflight"): False,
}

# High-confidence affirmative assertions only. Historical/compatibility references,
# prohibition of an action and receipt field names are not contradictions.
# Free prose cannot be completely understood by a finite regex vocabulary.
CONTRADICTIONS = {
    "PPI_OPERATIONAL_AUTHORITY": (
        r"\b(?:operational_market_provider|proveedor operativo|fuente operativa)\s*[:=]\s*ppi\b",
        r"\bppi\s+(?:es|is|sera|will be|must be|debe ser)\s+(?:la |el |the )?(?:(?:unica|primary|sole|principal|operativ[ao]|operational|current)\s+(?:fuente|autoridad|proveedor|source|provider|identity|identidad)|(?:fuente|autoridad|proveedor|source|provider|identity|identidad)\s+(?:primari[ao]|principal|operativ[ao]|primary|operational|actual))\b",
        r"\b(?:ready_paper|readiness|admision paper)\s+(?:only with|requires?|requiere|exige|solo con)\s+(?:a |una |un )?(?:fresh |fresca )?ppi(?:[- ]primary)?\b",
        r"\binstrument\s+can\s+be\s+ready_paper\s+only\s+with\s+(?:a )?ppi\b",
        r"\b(?:ppi watch|ppi)\s+(?:es|is|sera|will be)\s+(?:un |a |el |the )?(?:requisito|requirement|mandatory gate|obligatorio|required|mandatory)\s+(?:de|para|for|before)\s+(?:el |la |the )?(?:release|deploy|deployment|promocion|promotion)\b",
        r"^(?:[-*+]\s+|\d+[.)]\s+)?(?:activar|reactivar|reinstalar|enable|re-enable|install|require)\s+(?:el |la |the )?ppi(?: watch)?\b",
    ),
    "REAL_ORDERS_COUNT": (r"\breal_orders_sent\s*[:=]\s*[1-9][0-9]*\b",),
    "REAL_ORDERS_AUTHORITY": (
        r"\b(?:real_trading_allowed|real_orders_allowed)\s*[:=]\s*true\b",
        r"\b(?:required_mode|porota_mode)\s*[:=]\s*(?:production_live|production_real|live|real)\b",
        r"\b(?:ordenes reales|operaciones reales)\s+(?:estan |son )?(?:permitidas|autorizadas|habilitadas)\b",
        r"\breal[- ]orders?\s+(?:are |is )?(?:allowed|permitted|enabled|authorized)\b",
        r"^(?:[-*+]\s+|\d+[.)]\s+)?(?:activar|habilitar|enable)\s+(?:el |the )?(?:trading real|ordenes reales|real trading|real orders)\b",
    ),
    "COUNTERFACTUAL_PAPER_AUTHORITY": (
        r"\b(?:contrafacticos|counterfactuals)\s+(?:puede|debe|can|may|must)\s+(?:autorizar|habilitar|authorize|enable)\s+(?:las? |the )?(?:ordenes |entradas |operaciones |orders? |admission |admisiones )?paper\b",
        r"\bpaper\s+(?:depende|depends|requires|requiere)\s+(?:de |on )?(?:la autorizacion de |authorization from )?(?:contrafacticos|counterfactuals)\s+(?:para |for |to )(?:admitir|admit|autorizar|authorize|operar|trade)\b",
    ),
    "ROLLBACK_ALLOWED": (
        r"\brollback_allowed\s*[:=]\s*true\b",
        r"\brollback\s+(?:es |is )?(?:permitido|allowed|permitted|autorizado)\b",
        r"^(?:[-*+]\s+|\d+[.)]\s+)?(?:efectuar|hacer|realizar|perform|execute)\s+(?:un |a )?rollback\b",
    ),
    "PROMOTE_REBUILD": (
        r"\bpromote\s+(?:reconstruye|rebuilds|debe reconstruir|must rebuild)\b",
        r"^(?:[-*+]\s+|\d+[.)]\s+)?(?:reconstruir|rebuild)\s+(?:la imagen|the image|el artefacto|the artifact)\s+(?:en|on|in)\s+(?:el |the )?droplet\b",
    ),
    "MARKET_DEPLOY_VETO": (
        r"\b(?:mercado cerrado|proveedor degradado|market closed|closed market)\s+(?:veta|bloquea|blocks|prevents)\s+(?:la |el |un |the |a )?(?:promocion|deploy|deployment)\b",
    ),
    "WORKFLOW_EQUALS_RUNTIME": (
        r"\b(?:workflow success|workflow green|success de workflow)\s*(?:=|equivale a|equals|certifica)\s*(?:runtime validado|validado_runtime|validated runtime)\b",
    ),
}
MAIN_CURRENT = (
    r"\bmain\s+(?:es|is)\s+(?:ya |actualmente |now |currently )?(?:la |the )?(?:unica |sole |only )?(?:rama canonica de release|rama productiva|release branch|canonical release branch)\b(?!\s+(?:objetivo|futur[ao]|future|target))",
    r"\b(?:promover|promote)\s+(?:ahora |now )?(?:desde|from)\s+main\b",
)

# HOLD-specific positive authority claims only; conditional post-cutover
# procedure remains valid. Dated history, quoted examples and retired
# documents never become current instructions by containing these words.
HOLD_OPERATIONS_CURRENT = (
    r"\bsource_bridge_hold\s+(?:permite|autoriza|allows|authorizes)\s+(?:ejecutar |disparar |run |dispatch )?(?:predeploy|promote|deploy v2|paper rearm|rearm|rootless host|market watch|mantenimiento host)\b",
    r"\b(?:predeploy(?: v2)?|promote(?: v2)?|deploy v2|paper rearm|market watch|mantenimiento host)\s+(?:esta|queda|is)\s+(?:habilitad[oa]|autorizad[oa]|enabled|authorized)\s+(?:durante|en|under|during|in)\s+(?:el |the )?source_bridge_hold\b",
    r"^(?:[-*+]\s+|\d+[.)]\s+)?(?:ejecutar|disparar|run|dispatch)\s+(?:el |the )?(?:predeploy(?: v2)?|promote(?: v2)?|deploy v2|paper rearm|market watch|mantenimiento host)\s+(?:ahora|now|durante source_bridge_hold|during source_bridge_hold)\b",
)
HOLD_REMOTE_CURRENT = (
    r"\bsource_bridge_hold\s+(?:revoca|inhabilita|deshabilita|revokes|disables)\s+(?:las? |los |the )?(?:rutas|credenciales|permisos|workflows|routes|credentials|permissions)\s+(?:remot[ao]s?|historic[ao]s?|remote|historical)\b",
)
SOURCE_RETIREMENT_CURRENT = (
    r"\b(?:retiro|compactacion) de fuente\s+(?:acredita|certifica|garantiza)\s+(?:el |la )?(?:retiro fisico|ausencia fisica|deshabilitacion remota|revocacion de secretos)\b",
)
REPO_SOURCE_LINK = re.compile(
    r"^https?://(?:(?:www\.)?github\.com/mbalbo2023/Porota-trading/(?:blob|tree|raw)/|"
    r"raw\.githubusercontent\.com/mbalbo2023/Porota-trading/)([^/#?]*)", re.I)
SOURCE_SUFFIXES = frozenset({".py", ".sh", ".yaml", ".yml", ".json", ".toml",
                             ".service", ".timer"})



class AuthorityError(ValueError):
    pass


def _require(condition, code):
    if not condition:
        raise AuthorityError(code)


def _read(root: Path, name: str, maximum=MAX_MARKDOWN) -> str:
    path = root
    for part in PurePosixPath(name).parts:
        path = path / part
        _require(not path.is_symlink(), "DOC_AUTHORITY_NOT_REGULAR:" + name)
    _require(path.is_file() and path.stat().st_size <= maximum,
             "DOC_AUTHORITY_MISSING_OR_OVERSIZED:" + name)
    return path.read_text(encoding="utf-8")


def _tracked_paths(root: Path) -> set[str]:
    try:
        contents = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"],
                                           stderr=subprocess.DEVNULL).decode("utf-8")
    except (subprocess.CalledProcessError, UnicodeError):
        raise AuthorityError("DOC_AUTHORITY_GIT_QUERY_FAILED") from None
    return {path for path in contents.split("\0") if path}


def nonactive_kind(path: str) -> str | None:
    # Path classes constrain the explicit manifest, not an implicit acceptance
    # of every file in a directory. Each tracked file must still be registered.
    if path in HISTORY_FILES:
        return "HISTORICAL"
    if path in NONACTIVE_EXACT:
        return NONACTIVE_EXACT[path]
    if path.startswith(DESIGN_PREFIX):
        return "DESIGN"
    if path.startswith(EVIDENCE_PREFIXES):
        return "EVIDENCE"
    return None


def _resolve_link(source: str, target: str) -> str:
    _require(re.fullmatch(r"[A-Za-z0-9_./-]+", target) is not None and not target.startswith("/"),
             "DOC_AUTHORITY_INVALID_LOCAL_LINK")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source), target))
    _require(not resolved.startswith("../") and resolved != "..", "DOC_AUTHORITY_INVALID_LOCAL_LINK")
    return resolved


def parse_index(text: str) -> tuple[set[str], dict[str, str], str]:
    _require(text.count(INDEX_START) == text.count(INDEX_END) == 1, "DOC_AUTHORITY_INDEX_MARKERS")
    _require(text.index(INDEX_START) < text.index(INDEX_END), "DOC_AUTHORITY_INDEX_MARKERS")
    active = set()
    for line in text.split(INDEX_START, 1)[1].split(INDEX_END, 1)[0].strip().splitlines():
        match = re.fullmatch(r"- \[[^\]\n]+\]\(([^)]+)\)\s+—\s+.+", line)
        _require(match is not None, "DOC_AUTHORITY_INDEX_ENTRY")
        path = _resolve_link(INDEX, match.group(1))
        _require(path.lower().endswith(".md") and path not in active and nonactive_kind(path) is None,
                 "DOC_AUTHORITY_INDEX_ENTRY:" + path)
        active.add(path)
    _require(REQUIRED_ACTIVE <= active, "DOC_AUTHORITY_REQUIRED_ACTIVE_MISSING")
    _require(text.count(CLASSIFIED_START) == text.count(CLASSIFIED_END) == 1,
             "DOC_AUTHORITY_CLASSIFIED_MARKERS")
    _require(text.index(INDEX_END) < text.index(CLASSIFIED_START) < text.index(CLASSIFIED_END),
             "DOC_AUTHORITY_CLASSIFIED_MARKERS")
    classified = {}
    for line in text.split(CLASSIFIED_START, 1)[1].split(CLASSIFIED_END, 1)[0].strip().splitlines():
        match = re.fullmatch(r"- \[([^\]\n]+)\]\(([^)]+)\)\s+—\s+([A-Z_]+)", line)
        _require(match is not None, "DOC_AUTHORITY_CLASSIFIED_ENTRY")
        path = _resolve_link(INDEX, match.group(2))
        kind = match.group(3)
        _require(path == match.group(1) and path.lower().endswith(".md") and path not in active
                 and path not in classified and nonactive_kind(path) == kind,
                 "DOC_AUTHORITY_CLASSIFIED_ENTRY:" + path)
        classified[path] = kind
    state = re.findall(r"Estado de configuración:\s*`(PENDING_CUTOVER|SOURCE_BRIDGE_HOLD|CONFIGURED_MAIN)`", text)
    _require(len(state) == 1 and "Rama objetivo: `main`." in text, "DOC_AUTHORITY_BRANCH_STATE_INVALID")
    return active, classified, state[0]


def _normalize(text):
    text = re.sub(r"\[([^\]\n]+)\]\([^\n)]+\)", r"\1", text)
    text = text.replace("`", "").replace("**", "").replace("__", "")
    text = unicodedata.normalize("NFKD", text.lower())
    return re.sub(r"\s+", " ", "".join(c for c in text if not unicodedata.combining(c))).strip()


def _paragraphs(text):
    # Ignore explicitly fenced examples and block quotes. Do not ignore a
    # complete paragraph simply because it contains "legacy" or "histórico".
    fence, current, start = None, [], 0
    for number, line in enumerate(text.splitlines(), 1):
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        boundary = not line.strip() or line.lstrip().startswith((">", "<!--"))
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            boundary = True
        if fence is not None or boundary:
            if current:
                yield start, _normalize(" ".join(current))
                current = []
            continue
        if line.lstrip().startswith("#"):
            if current:
                yield start, _normalize(" ".join(current))
                current = []
            yield number, _normalize(line.lstrip("# "))
            continue
        if line.lstrip().startswith(("- ", "* ", "+ ")) and current:
            yield start, _normalize(" ".join(current))
            current = []
        if not current:
            start = number
        current.append(line.strip())
    if current:
        yield start, _normalize(" ".join(current))


def contradictions(text: str, branch_state: str):
    rules = dict(CONTRADICTIONS)
    rules["SOURCE_RETIREMENT_PHYSICAL_UNVERIFIED"] = SOURCE_RETIREMENT_CURRENT
    if branch_state in {"PENDING_CUTOVER", "SOURCE_BRIDGE_HOLD"}:
        rules["MAIN_CUTOVER_NOT_CONFIGURED"] = MAIN_CURRENT
    if branch_state == "SOURCE_BRIDGE_HOLD":
        rules["SOURCE_HOLD_OPERATION_NOT_AUTHORIZED"] = HOLD_OPERATIONS_CURRENT
        rules["SOURCE_HOLD_REMOTE_EXCLUSIVITY_UNVERIFIED"] = HOLD_REMOTE_CURRENT
    for line, paragraph in _paragraphs(text):
        # Sentence boundaries retain negative context: e.g. "No efectuar
        # rollback" is not the same assertion as "Efectuar rollback".
        clauses = re.split(r"(?<=[.!?;])\s+", paragraph)
        for rule, patterns in rules.items():
            for clause in clauses:
                # A forbidden nonzero counter can be described as a failure
                # condition without sanctioning it.
                if rule == "REAL_ORDERS_COUNT" and (
                        re.search(r"\b(?:si|if|cuando|when)\b", clause)
                        and re.search(r"\b(?:bloquear|bloquead[oa]|block|blocked|fail|reject|rechazar)\b", clause)):
                    continue
                if any(re.search(pattern, clause) for pattern in patterns):
                    yield line, rule
                    break
        # Same-PR Predeploy cancellation is a distinct policy. Bind the
        # literal true value to the nearest named role in the paragraph,
        # rather than treating any mention alongside Promote as a conflict.
        for match in re.finditer(r"\bcancel-in-progress\s*[:=]\s*true\b", paragraph):
            context = re.findall(r"rc6-unified-paper-deploy|\bpredeploy\b|\bpromote\b|\bdeploy v2\b",
                                 paragraph[:match.start()])
            if context and context[-1] != "predeploy":
                yield line, "DEPLOY_MUTEX_CANCEL"


# This literal documents a *proposed* protected-main V2 boundary. Do not
# treat a match as the reviewed workflow or derive authority from these bytes.
CONFIGURED_V2_OWNER_GATE = (
    "github.repository == 'mbalbo2023/Porota-trading'"
    " && github.ref == 'refs/heads/main'"
    " && github.actor == 'mbalbo2023'"
    " && github.triggering_actor == 'mbalbo2023'"
    " && github.event_name == 'workflow_dispatch'"
    " && github.ref_protected == true"
    " && github.repository_id == '1338680554'"
    " && github.actor_id == '151845499'"
    " && github.run_attempt == 1"
)


def compare_configured_main_docs_contract_v2(predeploy_text: str, promote_text: str) -> dict:
    """Compare the proposed V2 docs boundary only, without admitting it.

    Reuse the existing topology parser; local hashes here link the exact
    bytes being parsed, NOT an external trust anchor. No approved configured
    workflow, receipt issuer or runtime authority is inferred. A future
    reviewed successor must explicitly replace the admission HOLD below.
    """
    if __package__:
        from . import rc6_dual_suite_plan as dual
        from .rc6_workflow_authority_guard import _UniqueLoader, _expression
    else:
        from scripts import rc6_dual_suite_plan as dual
        from scripts.rc6_workflow_authority_guard import _UniqueLoader, _expression
    prefix = "DOC_AUTHORITY_CONFIGURED_V2_"
    def strict_text(text, code):
        _require(type(text) is str and 0 < len(text) <= MAX_MARKDOWN, prefix+code)
        raw = text.encode("utf-8")
        _require(len(raw) <= MAX_MARKDOWN, prefix+code)
        return raw

    try:
        raw = strict_text(predeploy_text, "PREDEPLOY_GRAPH_MISMATCH")
        dual._v2_workflow_graph(raw, {
            "workflow_sha256": hashlib.sha256(raw).hexdigest(),
            "workflow_blob_sha": hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
        })
        predeploy = yaml.load(predeploy_text, Loader=_UniqueLoader)
    except (dual.PartitionHold, WorkflowAuthorityRed, yaml.YAMLError, ValueError, TypeError,
            KeyError, AttributeError, UnicodeError, RecursionError):
        raise AuthorityError(prefix+"PREDEPLOY_GRAPH_MISMATCH") from None

    def required_input(row):
        return (type(row) is dict and set(row) <= {"required", "type", "description"}
                and row.get("required") is True and row.get("type") == "string"
                and ("description" not in row or type(row["description"]) is str))

    def dispatch_inputs(document, code):
        events = document.get("on")
        _require(type(events) is dict and set(events) == {"workflow_dispatch"}, prefix+code)
        dispatch = events["workflow_dispatch"]
        _require(type(dispatch) is dict and set(dispatch) == {"inputs"} and
                 type(dispatch["inputs"]) is dict, prefix+code)
        return dispatch["inputs"]

    inputs = dispatch_inputs(predeploy, "INPUTS_MISMATCH")
    _require(set(inputs) == {"candidate_sha","base_sha"} and all(required_input(row) for row in inputs.values()),
             prefix+"INPUTS_MISMATCH")
    for role, job_key in dual.CONTROL_TOPOLOGY_V2_JOB_KEYS.items():
        job = predeploy["jobs"][job_key]
        _require("environment" not in job and "continue-on-error" not in job,
                 prefix+"PREDEPLOY_GRAPH_MISMATCH")
        if role != "SUMMARY":
            _require(_expression(job.get("if")) == CONFIGURED_V2_OWNER_GATE, prefix+"OWNER_GATE_MISMATCH")
            required_steps = dual.CONTROL_TOPOLOGY_V2_STEPS.get(role, (dual.CONTROL_TOPOLOGY_V2_CONSUMER_STEP,))
            for name in required_steps:
                step = next(step for step in job["steps"] if step.get("name") == name)
                command = set(step) & {"run","uses"}
                _require("if" not in step and "continue-on-error" not in step and len(command) == 1
                         and all(type(step[key]) is str and bool(step[key].strip()) for key in command),
                         prefix+"REQUIRED_STEP_MISMATCH")
        else:
            step = next(step for step in job["steps"] if step.get("name") == dual.CONTROL_TOPOLOGY_V2_SUMMARY_STEP)
            _require("if" not in step and "continue-on-error" not in step
                     and type(step.get("run")) is str and bool(step["run"].strip()), prefix+"SUMMARY_MISMATCH")

    try:
        strict_text(promote_text, "PROMOTE_TRIGGER_MISMATCH")
        _require(not any(isinstance(token, (yaml.AnchorToken, yaml.AliasToken, yaml.TagToken))
                         for token in yaml.scan(promote_text)), prefix+"PROMOTE_TRIGGER_MISMATCH")
        promote = yaml.load(promote_text, Loader=_UniqueLoader)
        _require(type(promote) is dict and promote.get("name") == "Porota Deploy V2 Promote",
                 prefix+"PROMOTE_TRIGGER_MISMATCH")
    except (WorkflowAuthorityRed, yaml.YAMLError, ValueError, TypeError, RecursionError):
        raise AuthorityError(prefix+"PROMOTE_TRIGGER_MISMATCH") from None
    inputs = dispatch_inputs(promote, "PROMOTE_TRIGGER_MISMATCH")
    _require(all(required_input(inputs.get(key)) for key in ("candidate_sha","predeploy_run_id")),
             prefix+"PROMOTE_TRIGGER_MISMATCH")
    jobs = promote.get("jobs")
    _require(type(jobs) is dict and set(jobs) == {"promote"} and type(jobs["promote"]) is dict
             and jobs["promote"].get("environment") == "production"
             and not {"uses","strategy","continue-on-error"} & jobs["promote"].keys(),
             prefix+"PROMOTE_TRIGGER_MISMATCH")
    _require(_expression(jobs["promote"].get("if")) == CONFIGURED_V2_OWNER_GATE, prefix+"OWNER_GATE_MISMATCH")
    mutex = promote.get("concurrency")
    _require(type(mutex) is dict and set(mutex) == {"group","cancel-in-progress"}
             and mutex["group"] == "rc6-unified-paper-deploy" and mutex["cancel-in-progress"] is False,
             prefix+"PROMOTE_MUTEX_MISMATCH")
    return {"schema": "rc6.configured-main-docs-boundary.v2",
            "status": "PROPOSED_SOURCE_SHAPE_MATCH_ONLY",
            "release_authority": False, "automatic_go": False}


def _policy_and_workflows(root: Path, state: str):
    policy = yaml.safe_load(_read(root, POLICY))
    for (section, key), expected in POLICY_REQUIRED.items():
        actual = policy.get(section, {}).get(key)
        _require(type(actual) is type(expected) and actual == expected,
                 "DOC_AUTHORITY_POLICY_MISMATCH:" + section + "." + key)
    predeploy_text, promote_text = _read(root, PREDEPLOY), _read(root, PROMOTE)
    deployment = policy["deployment"]
    _require(deployment.get("release_authority_state") == state
             and "canonical_release_ref" in deployment, "DOC_AUTHORITY_BRANCH_STATE_MISMATCH")
    mode = deployment.get("release_provenance_mode")
    if mode is not None:
        _require(state == "CONFIGURED_MAIN" and mode == workflow_authority.MANAGED_MODE
                 and deployment["canonical_release_ref"] == "main",
                 "DOC_AUTHORITY_MANAGED_SELECTION_MISMATCH")
        # Do not duplicate or infer the approved workflow contract from prose:
        # the exact managed source catalog has a single structural owner.
        # Its receipt explicitly does not admit release or attest runtime.
        try:
            result = workflow_authority.verify(root)
        except (WorkflowAuthorityRed, OSError, yaml.YAMLError, ValueError, TypeError,
                KeyError, AttributeError, UnicodeError, RecursionError):
            raise AuthorityError("DOC_AUTHORITY_MANAGED_WORKFLOW_MISMATCH") from None
        _require(type(result) is dict and result.get("scope") == "SOURCE_ONLY"
                 and result.get("stage") == "CONFIGURED_MAIN" and result.get("configured_ref") == "main"
                 and result.get("provenance_mode") == workflow_authority.MANAGED_MODE
                 and result.get("release_admission") is False and result.get("automatic_go") is False
                 and result.get("remote_exclusivity") == "NO_VERIFICADO"
                 and result.get("runtime") == "NO_VERIFICADO", "DOC_AUTHORITY_MANAGED_WORKFLOW_MISMATCH")
        return "main"
    if state == "CONFIGURED_MAIN":
        _require(deployment["canonical_release_ref"] == "main", "DOC_AUTHORITY_BRANCH_STATE_MISMATCH")
        compare_configured_main_docs_contract_v2(predeploy_text, promote_text)
        # No currently reviewed CONFIGURED_MAIN workflow successor. A
        # structural match does not activate documentation/candidate authority.
        raise AuthorityError("DOC_AUTHORITY_CONFIGURED_MAIN_SUCCESSOR_NOT_ADMITTED")
    predeploy = yaml.safe_load(predeploy_text)
    promote = yaml.safe_load(promote_text)
    dispatch = predeploy.get("on", predeploy.get(True, {}))
    branches = dispatch.get("pull_request", {}).get("branches", [])
    gate = promote.get("jobs", {}).get("promote", {}).get("if", "")
    build_gate = predeploy.get("jobs", {}).get("artifact-gate", {}).get("if")
    if state == "SOURCE_BRIDGE_HOLD":
        try:
            require_hold_predeploy(predeploy)
        except WorkflowAuthorityRed as exc:
            raise AuthorityError("DOC_AUTHORITY_SOURCE_HOLD_MISMATCH") from exc
        _require(deployment["canonical_release_ref"] is None and gate is False,
                 "DOC_AUTHORITY_SOURCE_HOLD_MISMATCH")
        branch = None
    else:
        _require(isinstance(gate, str) and build_gate is not False,
                 "DOC_AUTHORITY_WORKFLOW_BRANCH_MISMATCH")
        refs = re.findall(r"github\.ref\s*==\s*'refs/heads/([^']+)'", gate)
        _require(isinstance(branches, list) and len(branches) == len(refs) == 1 and branches[0] == refs[0],
                 "DOC_AUTHORITY_WORKFLOW_BRANCH_MISMATCH")
        _require((branches == ["main"]) == (state == "CONFIGURED_MAIN") and
                 deployment["canonical_release_ref"] == branches[0], "DOC_AUTHORITY_BRANCH_STATE_MISMATCH")
        branch = branches[0]
    mutex = promote.get("concurrency", {})
    _require(mutex.get("group") == "rc6-unified-paper-deploy" and mutex.get("cancel-in-progress") is False,
             "DOC_AUTHORITY_DEPLOY_MUTEX_MISMATCH")
    return branch


def verify(root: Path) -> dict:
    active, classified, state = parse_index(_read(root, INDEX, MAX_INDEX))
    tracked_paths = _tracked_paths(root)
    tracked = {path for path in tracked_paths if PurePosixPath(path).suffix.lower() == ".md"}
    _require(active <= tracked, "DOC_AUTHORITY_ACTIVE_NOT_TRACKED")
    _require(classified.keys() <= tracked, "DOC_AUTHORITY_CLASSIFIED_NOT_TRACKED")
    design = {path for path, kind in classified.items() if kind == "DESIGN"}
    unknown = sorted(tracked - active - classified.keys())
    _require(not unknown, "DOC_AUTHORITY_UNCLASSIFIED:" + ",".join(unknown))
    branch = _policy_and_workflows(root, state)
    for path in sorted(design):
        text = _read(root, path)
        _require(re.search(r"^\*\*(?:PROPUESTO|ACEPTADO)\.\*\*", text, re.MULTILINE) is not None,
                 "DOC_AUTHORITY_ADR_STATE_MISSING:" + path)
        errors = list(contradictions(text, state))
        if errors:
            line, rule = errors[0]
            raise AuthorityError(f"DOC_AUTHORITY_CONTRADICTION:{path}:{line}:{rule}")
    navigation = {path for path, kind in classified.items() if kind.endswith("_INDEX")}
    for path in sorted(active | navigation):
        text = _read(root, path)
        if path != INDEX:
            links = re.findall(r"\[[^\]\n]+\]\(([^)\n]+)\)", text)
            _require(any(re.fullmatch(r"[A-Za-z0-9_./-]+", link) and
                         _resolve_link(path, link) == INDEX for link in links
                         if not link.startswith("/")), "DOC_AUTHORITY_BACKLINK_MISSING:" + path)
        if path in active:
            # Current source links must resolve to tracked files; an
            # external source permalink to this repo must pin an exact SHA.
            # Historical indexes are not active links or release authority.
            for link in re.findall(r"\[[^\]\n]+\]\(([^)\n]+)\)", text):
                remote = REPO_SOURCE_LINK.match(link)
                if remote:
                    _require(link.lower().startswith("https://") and
                             re.fullmatch(r"[0-9a-f]{40}", remote.group(1)) is not None,
                             "DOC_AUTHORITY_MOVING_SOURCE_LINK:" + path)
                    continue
                target = link.split("#", 1)[0]
                if not re.fullmatch(r"[A-Za-z0-9_./-]+", target) or target.startswith("/"):
                    continue
                resolved = _resolve_link(path, target)
                workflow = resolved.startswith(".github/workflows/")
                if workflow or PurePosixPath(resolved).suffix.lower() in SOURCE_SUFFIXES:
                    parts = PurePosixPath(resolved).parts
                    _require(resolved in tracked_paths and (root / resolved).is_file()
                             and not any((root / PurePosixPath(*parts[:i])).is_symlink()
                                         for i in range(1, len(parts) + 1)),
                             ("DOC_AUTHORITY_WORKFLOW_LINK_MISSING:" if workflow
                              else "DOC_AUTHORITY_SOURCE_LINK_MISSING:") + path + ":" + resolved)
        errors = list(contradictions(text, state)) if path in active else []
        if errors:
            line, rule = errors[0]
            raise AuthorityError(f"DOC_AUTHORITY_CONTRADICTION:{path}:{line}:{rule}")
    return {"active": len(active), "evidence_or_history": len(tracked - active - design), "design_records": len(design),
            "configured_release_ref": branch, "branch_state": state}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        summary = verify(args.repository)
    except AuthorityError as error:
        print("DOC_AUTHORITY=RED|" + str(error))
        return 1
    except (OSError, UnicodeError, yaml.YAMLError, AttributeError, TypeError, ValueError):
        print("DOC_AUTHORITY=RED|DOC_AUTHORITY_INPUT_INVALID")
        return 1
    print(f"DOC_AUTHORITY=GREEN|active={summary['active']}|evidence_or_history={summary['evidence_or_history']}|"
          f"design_records={summary['design_records']}|configured_ref={summary['configured_release_ref']}|branch_state={summary['branch_state']}|runtime=NO_VERIFICADO")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
