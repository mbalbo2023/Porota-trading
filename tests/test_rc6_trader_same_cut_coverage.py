"""Source-only regression for the bounded same-cut coverage evidence contract."""
from copy import deepcopy
import json

import pytest

from scripts import rc6_trader_same_cut_coverage as audit


SHA, TREE = "a" * 40, "b" * 40
CAPTURE = {
    "release_sha": SHA, "release_tree": TREE,
    "capture_sha256": "c" * 64, "cut_sha256": "d" * 64,
    "document_sha256": "e" * 64,
}


def fixture():
    tables = (
        audit.TableSpec("main-table", "SQL", 4, "REQUIRED", 3, page_limit=20),
        audit.TableSpec("receipt-table", "IMMUTABLE_RECEIPT", 2, "NO_DETAIL_BY_DESIGN", 0,
                        page_limit=None),
        audit.TableSpec("empty-table", "SQL", 4, "REQUIRED", 3),
    )
    plans = tuple(audit.ViewSpec("/riesgo/posiciones", "default", viewport, tables)
                  for viewport in ("desktop", "tablet"))
    source, browser = [], []
    for plan in plans:
        common = dict(route=plan.route, variant=plan.variant, viewport=plan.viewport,
                      capture=deepcopy(CAPTURE), complete=True, truncated=False)
        source_tables, browser_tables = [], []
        for spec, total, visible, digest in zip(tables, (32, 3, 0), (20, 3, 0), ("1", "2", "3")):
            base = dict(table_id=spec.table_id, source_kind=spec.source_kind,
                        source_revision_sha256=digest * 64, complete=True, truncated=False)
            srows, brows = [], []
            for ordinal in range(min(10, visible)):
                has_detail = spec.detail_policy == "REQUIRED"
                detail_fields = (3 + ordinal % 2) if has_detail else 0
                srows.append(dict(ordinal=ordinal, row_fields=spec.row_fields,
                                  detail_fields=detail_fields))
                brows.append(dict(ordinal=ordinal, identity_matches=True,
                                  row_fields_observed=spec.row_fields,
                                  row_fields_matched=spec.row_fields,
                                  row_compared_ordinals=list(range(spec.row_fields)),
                                  detail_opened=has_detail,
                                  detail_identity_matches=has_detail,
                                  detail_fields_observed=detail_fields,
                                  detail_fields_matched=detail_fields,
                                  detail_compared_ordinals=list(range(detail_fields))))
            source_tables.append(dict(**base, independent_read_only=True,
                                      total_rows=total, rows=srows))
            browser_tables.append(dict(**base, visible_rows=visible, rows=brows))
        source.append(dict(**deepcopy(common), tables=source_tables))
        browser.append(dict(**deepcopy(common), tables=browser_tables,
                            visible_tables=[t.table_id for t in tables]))
    return plans, source, browser


def evaluate(plans, source, browser):
    return audit.validate_coverage(plans, source, browser,
                                   expected_release_sha=SHA, expected_release_tree=TREE)


@pytest.mark.parametrize("corrupt", [False, True])
def test_coverage_shape_never_asserts_unobserved_paper_ledger_zero(corrupt):
    plans, source, browser = fixture()
    if corrupt:
        browser.pop()
    result = evaluate(plans, source, browser)
    assert result["state"] == ("BLOQUEADO" if corrupt else "CONTRACT_COVERAGE_MATCHED")
    assert result["real_orders_sent"] is None
    assert result["ledger_state"] == "NO_VERIFICADO"
    assert result["validator_real_orders_sent"] == 0
    assert result["schema"] == "rc6.trader-same-cut-coverage.v2"


def assert_blocked(plans, source, browser):
    result = evaluate(plans, source, browser)
    assert result["state"] == "BLOQUEADO"
    assert result["reason"] != "MATCHED"
    assert result["runtime_state"] == result["universal_sql_state"] == "NO_VERIFICADO"
    assert result["real_orders_sent"] is None
    assert result["ledger_state"] == "NO_VERIFICADO"
    assert type(result["validator_real_orders_sent"]) is int and result["validator_real_orders_sent"] == 0
    return result


def test_valid_scope_counts_only_never_runtime_authority():
    result = evaluate(*fixture())
    assert result["state"] == "CONTRACT_COVERAGE_MATCHED"
    assert result["reason"] == "MATCHED"
    assert result["runtime_state"] == result["universal_sql_state"] == "NO_VERIFICADO"
    assert result["view_count"] == 2 and result["table_count"] == 6
    assert result["sql_table_count"] == 4 and result["non_sql_table_count"] == 2
    assert result["total_source_rows"] == 70
    assert result["visible_rows"] == 46 and result["sampled_rows"] == 26
    assert result["details_opened"] == 20
    assert result["row_fields_matched"] == 92 and result["detail_fields_matched"] == 70
    assert result["real_orders_sent"] is None
    assert result["ledger_state"] == "NO_VERIFICADO"
    assert type(result["validator_real_orders_sent"]) is int and result["validator_real_orders_sent"] == 0
    exported = json.dumps(result)
    for s in ("main-table", "/riesgo/posiciones", "receipt-table", SHA, "1" * 64):
        assert s not in exported


@pytest.mark.parametrize("mutator", [
    lambda s, b: b.pop(),                                 # omitted viewport
    lambda s, b: s.append(deepcopy(s[0])),                 # duplicated scope
    lambda s, b: b[0].update(variant="other"),             # wrong variant
    lambda s, b: b[0]["tables"].pop(),                      # omitted empty table
    lambda s, b: s[0]["tables"].pop(),                      # omitted independent source
    lambda s, b: b[0]["tables"].append(deepcopy(b[0]["tables"][0])),
    lambda s, b: b[0]["visible_tables"].pop(),              # hidden expected table
    lambda s, b: b[0]["visible_tables"].append("unknown"),  # unexpected table
    lambda s, b: b[0]["visible_tables"].append("main-table"),
    lambda s, b: b[0]["tables"][0]["rows"].pop(),            # sample short
    lambda s, b: s[0]["tables"][0]["rows"].pop(),
    lambda s, b: b[0]["tables"][0]["rows"].append(deepcopy(b[0]["tables"][0]["rows"][0])),
    lambda s, b: b[0]["tables"][0]["rows"][1].update(ordinal=0),
    lambda s, b: s[0]["tables"][0]["rows"][1].update(ordinal=0),
    lambda s, b: b[0]["tables"][0]["rows"].reverse(),       # reordered sample
    lambda s, b: b[0]["tables"][0]["rows"][1].update(identity_matches=False),
    lambda s, b: b[0]["tables"][0]["rows"][1].update(row_fields_observed=3),
    lambda s, b: b[0]["tables"][0]["rows"][1].update(row_fields_matched=3),
    lambda s, b: b[0]["tables"][0]["rows"][1].update(row_compared_ordinals=[0,1,1,3]),
    lambda s, b: b[0]["tables"][0]["rows"][1].update(row_compared_ordinals=[False,1,2,3]),
    lambda s, b: b[0]["tables"][0]["rows"][1].update(row_compared_ordinals=[0,1,2]),
    lambda s, b: s[0]["tables"][0]["rows"][1].update(row_fields=3),
    lambda s, b: b[0]["tables"][0]["rows"][1].update(detail_opened=False),
    lambda s, b: b[0]["tables"][0]["rows"][1].update(detail_identity_matches=False),
    lambda s, b: b[0]["tables"][0]["rows"][1].update(detail_fields_observed=3),
    lambda s, b: b[0]["tables"][0]["rows"][1].update(detail_fields_matched=3),
    lambda s, b: b[0]["tables"][0]["rows"][1].update(detail_compared_ordinals=[0,1,2,2]),
    lambda s, b: b[0]["tables"][0]["rows"][1].update(detail_compared_ordinals=[0,3,2,1]),
    lambda s, b: s[0]["tables"][0]["rows"][0].update(detail_fields=2),
    lambda s, b: b[0]["tables"][1]["rows"][0].update(detail_opened=True),
    lambda s, b: b[0]["tables"][1]["rows"][0].update(detail_fields_matched=1),
    lambda s, b: s[0]["tables"][2].update(total_rows=1),    # fake empty table
    lambda s, b: s[0]["tables"][2].update(independent_read_only=False),
    lambda s, b: b[0]["tables"][0].update(visible_rows=10), # first ten isn't whole page denominator
    lambda s, b: s[0]["tables"][0].update(total_rows=True),
    lambda s, b: b[0]["tables"][0]["rows"][0].update(ordinal=False),
    lambda s, b: b[0]["tables"][0]["rows"][0].update(identity_matches=1),
    lambda s, b: s[0]["tables"][0].update(total_rows=-1),
    lambda s, b: s[0]["tables"][0].update(truncated=True),
    lambda s, b: b[0].update(truncated=True),
    lambda s, b: s[0].update(complete=False),
    lambda s, b: b[0]["tables"][0].update(complete=False),
    lambda s, b: b[0]["capture"].update(document_sha256="f" * 64),
    lambda s, b: b[0]["capture"].update(cut_sha256="f" * 64),
    lambda s, b: s[0]["capture"].update(release_sha="f" * 40),
    lambda s, b: b[0]["capture"].update(release_tree="f" * 40),
    lambda s, b: b[0]["capture"].update(capture_sha256="f" * 64),
    lambda s, b: b[0]["tables"][0].update(source_revision_sha256="f" * 64),
    lambda s, b: [x[1]["capture"].update(document_sha256="f" * 64) for x in (s,b)],
    lambda s, b: [x[0]["tables"][1].update(source_kind="SQL") for x in (s,b)],
    lambda s, b: s[0]["tables"][0].update(source_revision_sha256="0" * 64),
    lambda s, b: s[0]["tables"][0].pop("independent_read_only"),
])
def test_negative_evidence(mutator):
    plans, source, browser = fixture()
    mutator(source, browser)
    assert_blocked(plans, source, browser)


def test_no_empty_or_self_selected_plan():
    plans, source, browser = fixture()
    assert_blocked((), [], [])
    assert_blocked(plans[:1], source[:1], browser[:1])
    assert_blocked(plans + (plans[0],), source, browser)
    assert_blocked(plans, [], [])


def test_private_payload_extension_rejected_not_echoed():
    plans, source, browser = fixture()
    marker = "DO_NOT_EXPORT_private_position_identifier"
    browser[0]["tables"][0]["rows"][0]["private_value"] = marker
    result = assert_blocked(plans, source, browser)
    assert marker not in json.dumps(result)


def test_later_page_and_explicit_no_table_view():
    table = audit.TableSpec("main-table", "SQL", 4, "REQUIRED", 3, offset=20, page_limit=20)
    plans = (audit.ViewSpec("/riesgo/posiciones", "next", "desktop", (table,)),
             audit.ViewSpec("/riesgo/posiciones", "next", "tablet", ()))
    _, source, browser = fixture()
    for evidence in (source, browser):
        evidence[0]["variant"] = evidence[1]["variant"] = "next"
        evidence[0]["tables"] = evidence[0]["tables"][:1]
        evidence[1]["tables"] = []
    source[0]["tables"][0]["total_rows"] = 27
    source[0]["tables"][0]["rows"] = source[0]["tables"][0]["rows"][:7]
    browser[0]["tables"][0]["visible_rows"] = 7
    browser[0]["tables"][0]["rows"] = browser[0]["tables"][0]["rows"][:7]
    browser[0]["visible_tables"], browser[1]["visible_tables"] = ["main-table"], []
    result = evaluate(plans, source, browser)
    assert result["state"] == "CONTRACT_COVERAGE_MATCHED"
    assert result["sampled_rows"] == result["details_opened"] == 7


def test_schema_never_accepts_missing_or_malformed_envelopes():
    plans, source, browser = fixture()
    for malformed in (None, {}, "not a receipt", [None]):
        assert_blocked(plans, malformed, browser)
        assert_blocked(plans, source, malformed)


def test_same_view_capture_not_reusable_by_another_route_variant():
    plans, source, browser = fixture()
    extra = tuple(audit.ViewSpec(p.route, "other", p.viewport, p.tables) for p in plans)
    for records in (source, browser):
        copies = deepcopy(records)
        for record in copies:
            record["variant"] = "other"
        records.extend(copies)
    assert_blocked(plans + extra, source, browser)


def test_cross_viewport_source_revision_and_total_are_same():
    plans, source, browser = fixture()
    source[1]["tables"][0]["total_rows"] = 33  # still renders the same 20
    assert_blocked(plans, source, browser)
    plans, source, browser = fixture()
    for receipt in (source, browser):
        receipt[1]["tables"][0]["source_revision_sha256"] = "f" * 64
    assert_blocked(plans, source, browser)


def test_receipts_cannot_omit_a_planned_table_together():
    plans, source, browser = fixture()
    for receipt in (source, browser):
        receipt[0]["tables"].pop()
    browser[0]["visible_tables"].pop()
    assert_blocked(plans, source, browser)


def test_expected_release_is_external_and_required():
    plans, source, browser = fixture()
    for expected in (None, "", "0" * 40, "f" * 40):
        result = audit.validate_coverage(plans, source, browser,
                                        expected_release_sha=expected,
                                        expected_release_tree=TREE)
        assert result["state"] == "BLOQUEADO"
