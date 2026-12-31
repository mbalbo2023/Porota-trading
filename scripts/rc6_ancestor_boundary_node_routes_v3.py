"""Pure private node routing proof; no modification of product/control runners.

Existing product and control profiles remain distinct. Only explicit full
nodeids with identical collection under both exact fixture checkouts can be
executed at historical V2 instead of current V3. No global skip or retirement.
"""
from __future__ import annotations
import hashlib
import json
import unicodedata
from scripts import rc6_ancestor_boundary_catalog_custody_v3 as custody
from scripts import rc6_ancestor_boundary_declaration_quorum_v3 as quorum

SCOPE_SHA = "ef9512c26f5e0ca3fbac6720a0605035568022f1db4ed81824fe238d131174ea"
PLAN_SHA = "3ea05869e7b026f7464def1622e9b90f3a5bdb92df23bd32f5be417a278a8af2"
SDK_SHA = "9b995ed0698f5d04f7a4b9ecdee11d5ae8337b2a86233a223950e62bd1fc63c3"
ROUTES = {
    "product": "PRODUCT_OFFLINE_UID1000_PYTHON3_12_16_ACTIVE_SDK_ABSENT",
    "control": "CONTROL_PYTHON3_11_EXACT_INI_NO_CONFTEST",
}
MAX_NODES = 50000
# The control collector invokes modules, never whole parent names as argv.
# Its private JSON report already has this byte ceiling; retain exact names
# solely for coverage comparison and private digest accounting.
CONTROL_REPORT_MAX_BYTES = 32 * 1024 * 1024
PARENT_ID_REASON_CODES=frozenset({
    "NODEID_COLLECTION_INVALID","NODEID_EMPTY_OR_UNBOUNDED","NODEID_NOT_STRING","NODEID_EMPTY",
    "NODEID_CHAR_LENGTH","NODEID_UTF8_ENCODING","NODEID_UTF8_BYTES","NODEID_NONPRINTABLE",
    "NODEID_CONTROL_OR_BIDI","NODEID_DUPLICATE","NODEID_TOTAL_BYTES_UNBOUNDED","PARENT_LIST",
})
FALSE = {"delegation_authority":False,"skip_authority":False,"automatic_go":False,
         "artifact_admission":False,"runtime_authority":False,"selector_admission":False}

class RouteHold(ValueError): pass


def need(ok, reason):
    if not ok: raise RouteHold("V3_NODE_ROUTE_"+reason)


def strict_pinned(raw, pin):
    need(type(raw) is bytes and 0<len(raw)<=512*1024 and hashlib.sha256(raw).hexdigest()==pin,"POLICY_PIN")
    def pairs(entries):
        result={}
        for k,v in entries:
            need(k not in result,"DUPLICATE_KEY");result[k]=v
        return result
    value=json.loads(raw,object_pairs_hook=pairs);need(type(value) is dict,"POLICY_SHAPE");return value


def fixed_routes(scope_raw, plan_raw, sdk_raw):
    scope,plan,sdk=(strict_pinned(raw,pin) for raw,pin in ((scope_raw,SCOPE_SHA),(plan_raw,PLAN_SHA),(sdk_raw,SDK_SHA)))
    current=set(scope["current_control"])|set(scope["added_current_control"])
    f=plan["future_control"]; ex=set(plan["application_discovery"]["proposed_control_only"])
    need(len(current)==78 and current==set(f["current_modules"]) and len(f["historical_modules"])==19
         and len(f["historical_exact_nodes"])==95 and len(ex)==91,"PRIOR_CARDINALITY")
    old=set(custody.LEGACY_V2_TEST_PATHS)
    control=old&current; product=old-ex
    sdk_modules=set(sdk["modules"])|{n.partition("::")[0] for n in sdk["nodeids"]}
    need(len(old)==13 and len(control)==2 and len(product)==12 and len(control&product)==1
         and product|control==old and not old&sdk_modules and not old&set(f["historical_modules"])
         and not old&{n.partition("::")[0] for n in f["historical_exact_nodes"]},"LEGACY_ROUTE")
    return {"product":sorted(product),"control":sorted(control)}


def parent_ids(value, *, route="product"):
    """Validate the full parent collection with its canonical identity rules.

    Parent discovery may contain unrelated long printable parameter IDs or
    other test layouts. Preserve their exact bytes, bounds and uniqueness
    using the already-reviewed product identity validator. The narrower
    legacy declaration/node validator below remains unchanged.
    """
    need(route in ROUTES,"ROUTE")
    if route=="control":return _control_parent_ids(value)
    from scripts import rc6_ci_shard_quorum as shards
    need(type(value) is list and 0<len(value)<=MAX_NODES,"PARENT_PARENT_LIST")
    # _nodeids rejects unprintable/control/BIDI/surrogate, duplicate or
    # oversized identities, and caps aggregate UTF-8 bytes.
    try:return set(shards._nodeids(value))
    except shards.ShardQuorumRed as exc:
        # Exact fixed reason vocabulary from the canonical byte validator.
        value=exc.args[0] if len(exc.args)==1 and type(exc.args[0]) is str else None
        prefix="RC6_SHARD_QUORUM_RED:"
        reason=value[len(prefix):] if value and value.startswith(prefix) else None
        if reason in PARENT_ID_REASON_CODES:raise RouteHold("V3_NODE_ROUTE_PARENT_"+reason) from None
        raise RouteHold("V3_NODE_ROUTE_PARENT_LIST") from None


def _control_parent_ids(value):
    """Exact control report identities; no product argv constraint applies.

    The private report reader already enforces the finite 32 MiB whole-report
    ceiling. Independently bound aggregate UTF-8 bytes here, not a speculative
    single-node character limit. No names are dispatched or publicly emitted.
    """
    from scripts import rc6_ci_shard_quorum as shards
    need(type(value) is list and 0<len(value)<=MAX_NODES,"PARENT_PARENT_LIST")
    total=0;seen=set()
    for node in value:
        need(type(node) is str,"PARENT_NODEID_NOT_STRING")
        need(bool(node),"PARENT_NODEID_EMPTY")
        try:encoded=node.encode("utf-8",errors="strict")
        except UnicodeEncodeError:raise RouteHold("V3_NODE_ROUTE_PARENT_NODEID_UTF8_ENCODING") from None
        total+=len(encoded)
        need(total<=CONTROL_REPORT_MAX_BYTES,"PARENT_NODEID_TOTAL_BYTES_UNBOUNDED")
        need(node.isprintable(),"PARENT_NODEID_NONPRINTABLE")
        need(not any(unicodedata.category(char) in {"Cc","Cf","Cs"}
                     or unicodedata.bidirectional(char) in shards._BIDI_CONTROLS
                     for char in node),"PARENT_NODEID_CONTROL_OR_BIDI")
        need(node not in seen,"PARENT_NODEID_DUPLICATE");seen.add(node)
    return seen


def parent_geometry(value, *, route="product"):
    checked=parent_ids(value,route=route)
    return {"count":len(checked),"max_node_chars":max(len(n) for n in checked),
            "over_legacy_char_limit":sum(len(n)>4096 for n in checked),
            "no_legacy_separator":sum("::" not in n for n in checked)}


def ids(value):
    """Only the exact reviewed legacy declaration/full-node subset."""

    need(type(value) is list and 0<len(value)<=MAX_NODES and all(type(n) is str and 0<len(n)<=4096
         and "::" in n and all(32<=ord(c)!=127 for c in n) for n in value)
         and len(set(value))==len(value),"NODE_LIST")
    return set(value)


def build_private_route(route, *, current, immutable, current_sources, sources, pins, scope_raw,plan_raw,sdk_raw,
                        moved, active=None, archive=None, previously_retired=()):
    """Plan only: current is actual parent selected list; immutable is real
    collection within same profile of exact historical legacy modules.

    `moved` is an explicit subset of full node IDs, never a module/path ignore
    or bare test base. Source inventory and old/current full route match are
    mandatory even if moving one node. Caller independently validates profile,
    both exact source/tree checkouts and actual original pytest reports.
    """
    routes=fixed_routes(scope_raw,plan_raw,sdk_raw);need(route in routes,"ROUTE")
    current_set,immutable_set=parent_ids(current,route=route),ids(immutable)
    modules=set(routes[route]); old_locus=[n for n in current if n.partition("::")[0] in modules]
    need(bool(old_locus) and set(old_locus)==immutable_set and len(old_locus)==len(immutable),"FULL_NODE_EQUIVALENCE")
    need(type(sources) is dict and type(current_sources) is dict and type(pins) is dict
         and set(sources)==set(current_sources)==set(pins)==modules and current_sources==sources,"SOURCE_SCOPE")
    declaration=quorum.verify_declarations(immutable,immutable,sources=sources,pins=pins)
    need(type(previously_retired) in (list,tuple) and all(type(n) is str for n in previously_retired)
         and not any(n.partition("[")[0] in previously_retired for n in old_locus),"LEGACY_RETIRE_COLLISION")
    if route=="product":
        active_set,archive_set=parent_ids(active),parent_ids(archive)
        need(not active_set&archive_set and active_set|archive_set==current_set and immutable_set<=active_set,"SDK_ROUTE")
    else:need(active is None and archive is None,"CONTROL_ROUTE")
    wanted=ids(moved)
    need(wanted<=immutable_set,"MOVE_UNKNOWN_NODE")
    # Exact node IDs in original order kept for private execution. Every
    # original selected node must execute once, irrespective of route.
    preserved=[n for n in current if n not in wanted]
    delegated=[n for n in current if n in wanted]
    need(len(preserved)+len(delegated)==len(current) and set(preserved)|set(delegated)==current_set
         and not set(preserved)&set(delegated),"PARTITION")
    return {"schema":"rc6.v3-private-node-route-plan.v1","route":route,"profile":ROUTES[route],
            "current":preserved,"immutable":delegated,"original":list(current),
            "all_legacy":old_locus,"declaration_quorum":declaration,**FALSE}


def verify_completed(plan, current_report, immutable_report, *, expected_original, expected_moved):
    """Verify exact phase-accounting of both same-profile parent subprocesses.

    Still no authentication/selector/skip authority; caller verifies actual
    subprocess execution, immutable source and same-run receipt independently.
    """
    need(type(plan) is dict and plan.get("schema")=="rc6.v3-private-node-route-plan.v1"
         and plan.get("route") in ROUTES and plan.get("profile")==ROUTES[plan["route"]]
         and all(plan.get(k) is False for k in FALSE),"PLAN")
    need(plan.get("original")==expected_original and set(plan.get("immutable",[]))==ids(expected_moved)
         and parent_ids(plan["original"],route=plan["route"])==parent_ids(expected_original,route=plan["route"]),"INDEPENDENT_PLAN_BINDING")
    seen=set()
    for label,report in (("current",current_report),("immutable",immutable_report)):
        expected=(parent_ids(plan[label],route=plan["route"]) if label=="current" else ids(plan[label]));need(not expected&seen,"DUPLICATE_ROUTE");seen|=expected
        need(type(report) is dict and set(report)=={"collected","selected","phases","deselected","collect_errors","log_failures","exit_code"}
            and all(type(report[k]) is int and report[k]==0 for k in ("deselected","collect_errors","log_failures","exit_code"))
            and report["collected"]==report["selected"]==plan[label],"EXECUTION_COLLECTION")
        phases=report["phases"];need(type(phases) is list and len(phases)==3*len(expected),"EXECUTION_PHASES")
        wanted={(n,p) for n in expected for p in ("setup","call","teardown")}; actual=set()
        for r in phases:
            need(type(r) is list and len(r)==4 and type(r[0]) is str and type(r[1]) is str
                 and r[2]=="passed" and r[3] is False,"EXECUTION_RED")
            pair=(r[0],r[1]);need(pair in wanted and pair not in actual,"EXECUTION_PHASE_DUPLICATE");actual.add(pair)
        need(actual==wanted,"EXECUTION_PHASES")
    need(seen==parent_ids(plan["original"],route=plan["route"]),"GLOBAL_COVERAGE")
    return {"schema":"rc6.v3-node-route-coverage.v1","route":plan["route"],"profile":plan["profile"],
            "original_count":len(plan["original"]),"current_count":len(plan["current"]),"immutable_count":len(plan["immutable"]),
            "original_sha256":quorum.digest(sorted(plan["original"])),"covered_sha256":quorum.digest(sorted(seen)),
            "immutable_nodeids_sha256":quorum.digest(sorted(plan["immutable"])),**FALSE}
