"""Bounded, sanitized coverage-contract validator; NOT a runtime audit or authority.

Callers must supply an independently maintained, explicit view/table plan, a
trusted independent source capture, and an actual browser comparison of the
same transient renderer bytes. This validator checks the shape and consistency
of those aggregate observations, not whether their producers are trustworthy
or executed. It neither reads runtime/SQL nor authenticates signatures. Never
derive the plan from the browser receipt; never use MATCHED as a release GO.

Only static route/template labels (not URLs containing user values), counts,
booleans and public release/capture digests belong in inputs. Row identities,
field names/values, raw documents and private query parameters must be compared
privately by the producers and never serialized into this contract. Unknown
keys are blocked; the returned receipt echoes no caller-controlled text/hash.
Capture/cut digest equality is a binding requirement, not evidence of atomicity
across data stores. Each independent source revision is separately typed.
"""
from dataclasses import dataclass
import re

SCHEMA = "rc6.trader-same-cut-coverage.v2"
VIEWPORTS = frozenset(("desktop", "tablet"))
SOURCE_KINDS = frozenset(("SQL", "IMMUTABLE_RECEIPT", "IMMUTABLE_FILE",
                          "HOST_OBSERVATION"))
DETAIL_POLICIES = frozenset(("REQUIRED", "NO_DETAIL_BY_DESIGN"))
SAMPLE_LIMIT = 10
MAX_VIEWS = 1024
MAX_TABLES = 128
MAX_FIELDS = 1024
MAX_COUNT = 2**63 - 1
ROUTE = re.compile(r"/(?:[a-z0-9_-]+(?:/[a-z0-9_-]+)*)?")
LABEL = re.compile(r"[A-Za-z0-9_-]{1,128}")


@dataclass(frozen=True)
class TableSpec:
    """Explicit table contract for the effective filters/page of one view.

    total_rows = independent full filtered source count, before pagination.
    Expected visible rows = max(0, total_rows - offset), capped by page_limit
    when supplied. Sample is the first min(10, expected visible rows).
    Fields are source-projected display fields; detail_fields_min is the
    declared floor, while exact detail counts may vary per sampled source row.
    """
    table_id: str
    source_kind: str
    row_fields: int
    detail_policy: str
    detail_fields_min: int
    offset: int = 0
    page_limit: int | None = 10


@dataclass(frozen=True)
class ViewSpec:
    """Static route, explicit sanitized variant, and viewport's table plan.

    No implicit route enumeration: a route with no visible tables must still
    appear in the plan and receipt. Each route/variant requires both viewports.
    """
    route: str
    variant: str
    viewport: str
    tables: tuple[TableSpec, ...]


class _InvalidEvidence(ValueError):
    """Only fixed reason codes ever leave the validator."""


def _need(condition, reason):
    if not condition:
        raise _InvalidEvidence(reason)


def _count(value, maximum=MAX_COUNT):
    return type(value) is int and 0 <= value <= maximum


def _label(value, pattern=LABEL):
    return type(value) is str and len(value) <= 256 and pattern.fullmatch(value) is not None


def _sha(value, width):
    return (type(value) is str and len(value) == width
            and all(c in "0123456789abcdef" for c in value)
            and value != "0" * width)


def _shape(value, fields):
    _need(type(value) is dict and value.keys() == fields, "INVALID_SCHEMA")


def _array(value, maximum):
    _need(type(value) is list and len(value) <= maximum, "INVALID_ARRAY")


def _complete(value):
    _need(value["complete"] is True and value["truncated"] is False,
          "INCOMPLETE_OR_TRUNCATED")


def _scope_key(data):
    route, variant, viewport = data["route"], data["variant"], data["viewport"]
    _need(_label(route, ROUTE) and _label(variant) and type(viewport) is str
          and viewport in VIEWPORTS, "INVALID_SCOPE")
    return route, variant, viewport


def _plan_index(plans):
    _need(type(plans) is tuple and 0 < len(plans) <= MAX_VIEWS, "INVALID_PLAN")
    index, siblings = {}, {}
    table_count = 0
    for view in plans:
        _need(type(view) is ViewSpec and type(view.tables) is tuple
              and len(view.tables) <= MAX_TABLES, "INVALID_PLAN")
        key = _scope_key({"route": view.route, "variant": view.variant,
                          "viewport": view.viewport})
        _need(key not in index, "DUPLICATE_PLAN_SCOPE")
        tables = {}
        for table in view.tables:
            _need(type(table) is TableSpec and _label(table.table_id)
                  and type(table.source_kind) is str and table.source_kind in SOURCE_KINDS
                  and type(table.detail_policy) is str and table.detail_policy in DETAIL_POLICIES
                  and _count(table.row_fields, MAX_FIELDS) and table.row_fields > 0
                  and _count(table.detail_fields_min, MAX_FIELDS)
                  and (table.detail_fields_min > 0) == (table.detail_policy == "REQUIRED")
                  and _count(table.offset)
                  and (table.page_limit is None or
                       (_count(table.page_limit) and table.page_limit > 0)),
                  "INVALID_TABLE_PLAN")
            _need(table.table_id not in tables, "DUPLICATE_PLAN_TABLE")
            tables[table.table_id] = table
        index[key] = tables
        table_count += len(tables)
        siblings.setdefault(key[:2], set()).add(key[2])
    _need(table_count > 0 and all(v == VIEWPORTS for v in siblings.values()),
          "INCOMPLETE_PLAN")
    return index


_CAPTURE_FIELDS = frozenset(("release_sha", "release_tree", "capture_sha256",
                             "cut_sha256", "document_sha256"))
_SCOPE_FIELDS = frozenset(("route", "variant", "viewport", "capture",
                           "complete", "truncated", "tables"))
_TABLE_FIELDS = frozenset(("table_id", "source_kind", "source_revision_sha256",
                           "complete", "truncated", "rows"))
_SRC_ROW_FIELDS = frozenset(("ordinal", "row_fields", "detail_fields"))
_BROWSER_ROW_FIELDS = frozenset(("ordinal", "identity_matches", "row_fields_observed",
                                 "row_fields_matched", "row_compared_ordinals", "detail_opened",
                                 "detail_identity_matches", "detail_fields_observed",
                                 "detail_fields_matched", "detail_compared_ordinals"))


def _capture(data, release_sha, release_tree):
    _shape(data, _CAPTURE_FIELDS)
    _need(_sha(data["release_sha"], 40) and data["release_sha"] == release_sha
          and _sha(data["release_tree"], 40) and data["release_tree"] == release_tree,
          "RELEASE_BINDING_MISMATCH")
    _need(all(_sha(data[key], 64)
              for key in ("capture_sha256", "cut_sha256", "document_sha256")),
          "INVALID_CAPTURE_DIGEST")


def _table_index(data, expected, *, browser):
    _array(data, MAX_TABLES)
    index = {}
    fields = _TABLE_FIELDS | ({"visible_rows"} if browser else
                              {"independent_read_only", "total_rows"})
    for table in data:
        _shape(table, fields)
        name = table["table_id"]
        _need(_label(name) and name in expected, "UNEXPECTED_TABLE")
        _need(name not in index, "DUPLICATE_TABLE")
        _complete(table)
        _need(type(table["source_kind"]) is str
              and table["source_kind"] == expected[name].source_kind,
              "SOURCE_KIND_MISMATCH")
        _need(_sha(table["source_revision_sha256"], 64), "INVALID_SOURCE_DIGEST")
        index[name] = table
    _need(index.keys() == expected.keys(), "MISSING_TABLE")
    return index


def _observations(data, expected, release_sha, release_tree, *, browser):
    _array(data, MAX_VIEWS)
    index = {}
    fields = _SCOPE_FIELDS | ({"visible_tables"} if browser else set())
    for view in data:
        _shape(view, fields)
        key = _scope_key(view)
        _need(key in expected, "UNEXPECTED_SCOPE")
        _need(key not in index, "DUPLICATE_SCOPE")
        _complete(view)
        _capture(view["capture"], release_sha, release_tree)
        tables = expected[key]
        if browser:
            visible = view["visible_tables"]
            _array(visible, MAX_TABLES)
            _need(all(_label(t) for t in visible)
                  and len(visible) == len(set(visible))
                  and set(visible) == tables.keys(), "VISIBLE_TABLE_INVENTORY_MISMATCH")
        index[key] = (view["capture"], _table_index(view["tables"], tables, browser=browser))
    _need(index.keys() == expected.keys(), "MISSING_SCOPE")
    return index


def _field_ordinals(observed, expected):
    # Field positions are non-identifying; repeated/missing field comparisons
    # cannot be hidden behind an equal aggregate field count.
    _array(observed, MAX_FIELDS)
    _need(len(observed) == expected
          and all(type(value) is int and value == position
                  for position, value in enumerate(observed)),
          "FIELD_ORDINAL_COVERAGE_MISMATCH")


def _table_parity(spec, source, browser, counts):
    _need(source["source_revision_sha256"] == browser["source_revision_sha256"],
          "SOURCE_BINDING_MISMATCH")
    _need(source["independent_read_only"] is True, "INDEPENDENT_SOURCE_REQUIRED")
    total = source["total_rows"]
    _need(_count(total), "INVALID_SOURCE_COUNT")
    visible = max(0, total - spec.offset)
    if spec.page_limit is not None:
        visible = min(visible, spec.page_limit)
    _need(_count(browser["visible_rows"]) and browser["visible_rows"] == visible,
          "VISIBLE_ROW_COUNT_MISMATCH")
    sample = min(SAMPLE_LIMIT, visible)
    srows, brows = source["rows"], browser["rows"]
    _array(srows, SAMPLE_LIMIT)
    _array(brows, SAMPLE_LIMIT)
    _need(len(srows) == len(brows) == sample, "SAMPLE_COUNT_MISMATCH")
    details = spec.detail_policy == "REQUIRED"
    for ordinal, (srow, brow) in enumerate(zip(srows, brows)):
        _shape(srow, _SRC_ROW_FIELDS)
        _shape(brow, _BROWSER_ROW_FIELDS)
        _need(all(_count(row["ordinal"], SAMPLE_LIMIT - 1) and row["ordinal"] == ordinal
                  for row in (srow, brow)), "SAMPLE_ORDER_MISMATCH")
        _need(brow["identity_matches"] is True, "ROW_IDENTITY_MISMATCH")
        _need(_count(srow["row_fields"], MAX_FIELDS) and srow["row_fields"] == spec.row_fields,
              "SOURCE_ROW_FIELD_CONTRACT_MISMATCH")
        _need(all(_count(brow[k], MAX_FIELDS) and brow[k] == srow["row_fields"]
                  for k in ("row_fields_observed", "row_fields_matched")),
              "ROW_FIELD_PARITY_MISMATCH")
        _field_ordinals(brow["row_compared_ordinals"], srow["row_fields"])
        nfields = srow["detail_fields"]
        _need(_count(nfields, MAX_FIELDS) and
              (nfields >= spec.detail_fields_min if details else nfields == 0),
              "SOURCE_DETAIL_FIELD_CONTRACT_MISMATCH")
        _need(brow["detail_opened"] is details and brow["detail_identity_matches"] is details,
              "DETAIL_IDENTITY_OR_OPEN_MISMATCH")
        _need(all(_count(brow[k], MAX_FIELDS) and brow[k] == nfields
                  for k in ("detail_fields_observed", "detail_fields_matched")),
              "DETAIL_FIELD_PARITY_MISMATCH")
        _field_ordinals(brow["detail_compared_ordinals"], nfields)
        counts["row_fields_matched"] += srow["row_fields"]
        counts["detail_fields_matched"] += nfields
        counts["details_opened"] += int(details)
    counts["table_count"] += 1
    counts["sql_table_count" if spec.source_kind == "SQL" else "non_sql_table_count"] += 1
    counts["total_source_rows"] += total
    counts["visible_rows"] += visible
    counts["sampled_rows"] += sample


def validate_coverage(plans, source_evidence, browser_evidence, *,
                      expected_release_sha, expected_release_tree):
    """Return sanitized aggregate parity only, or a fixed fail-closed reason.

    Both evidence arrays contain one exact scope record each; source table
    records provide an independent total and per-row expected field counts,
    browser table records provide discovery/visible count and private identity,
    field and dialog comparison results. See tests for the wire format.
    The expected release and explicit plan must be supplied from outside the
    two observed receipts. No signature or source provenance validation occurs
    here. Totals count table-view observations, not unique financial rows.
    """
    # This pure comparator never observes the deployed PAPER ledger. Its
    # absence of order-producing side effects is not evidence of ledger zero.
    base = {"schema": SCHEMA, "runtime_state": "NO_VERIFICADO",
            "universal_sql_state": "NO_VERIFICADO", "ledger_state": "NO_VERIFICADO",
            "real_orders_sent": None, "validator_real_orders_sent": 0}
    counts = dict.fromkeys(("view_count", "table_count", "sql_table_count",
                           "non_sql_table_count", "total_source_rows", "visible_rows",
                           "sampled_rows", "details_opened", "row_fields_matched",
                           "detail_fields_matched"), 0)
    try:
        _need(_sha(expected_release_sha, 40) and _sha(expected_release_tree, 40),
              "INVALID_EXPECTED_RELEASE")
        expected = _plan_index(plans)
        source = _observations(source_evidence, expected, expected_release_sha,
                               expected_release_tree, browser=False)
        browser = _observations(browser_evidence, expected, expected_release_sha,
                                expected_release_tree, browser=True)
        captures, used_capture_ids, sibling_sources = {}, {}, {}
        for key, tables in expected.items():
            scapture, stables = source[key]
            bcapture, btables = browser[key]
            _need(scapture == bcapture, "SAME_CAPTURE_MISMATCH")
            # Viewports must compare the same exact renderer capture; different
            # route variants must not reuse a capture id as their own evidence.
            sibling = key[:2]
            capture_id = scapture["capture_sha256"]
            _need(captures.setdefault(sibling, scapture) == scapture,
                  "CROSS_VIEWPORT_CAPTURE_MISMATCH")
            _need(used_capture_ids.setdefault(capture_id, sibling) == sibling,
                  "REUSED_CAPTURE")
            for name, spec in tables.items():
                stable, btable = stables[name], btables[name]
                _table_parity(spec, stable, btable, counts)
                source_anchor = (stable["source_kind"], stable["source_revision_sha256"],
                                 stable["total_rows"])
                anchor_key = (*sibling, name)
                _need(sibling_sources.setdefault(anchor_key, source_anchor) == source_anchor,
                      "CROSS_VIEWPORT_SOURCE_MISMATCH")
            counts["view_count"] += 1
    except _InvalidEvidence as error:
        return {**base, "state": "BLOQUEADO", "reason": str(error)}
    return {**base, **counts, "state": "CONTRACT_COVERAGE_MATCHED", "reason": "MATCHED"}
