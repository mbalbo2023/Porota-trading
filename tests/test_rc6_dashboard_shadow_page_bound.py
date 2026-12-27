"""Bounded dashboard normalization of already validated SHADOW report rows."""
from types import SimpleNamespace

import pytest

from rc6_trader_dashboard.datasets import shadow_rows

STAMP = "2026-12-26T12:00:00Z"


def projection(payload, *, offset=0, kind="economic_exit_lab"):
    return SimpleNamespace(offset=offset, shadow_fresh=True,
                           shadow={"state": "COMMITTED_COHERENT_SHADOW",
                                   "report": {"as_of": STAMP, kind: payload}})


class CountingRow(dict):
    decorated = 0

    def get(self, key, default=None):
        if key == "as_of":
            type(self).decorated += 1
        return super().get(key, default)


def test_shadow_rows_pages_17003_records_in_order_without_copying_offpage_rows():
    rows = [CountingRow(identity=f"synthetic-{i:05d}", entry_authority=True,
                        mode="UNTRUSTED", as_of=None if i % 2 else "individual-clock",
                        detail={"retained": i}) for i in range(17_003)]
    # Check every page, including the short last page, and boundary/unaligned offsets.
    for offset in (*range(0, len(rows), 10), 9, 16_999, 17_003, 17_009):
        CountingRow.decorated = 0
        page = shadow_rows(projection(rows, offset=offset), "exits")
        expected = rows[offset:offset+10]
        assert page.total == len(rows)
        assert page.offset == offset and page.as_of == STAMP
        assert page.state == "AVAILABLE"
        assert page.source == "CURRENT.json · laboratorio SHADOW"
        assert page.reason == "SHADOW; entry_authority=false"
        # Before the fix, .get('as_of') ran for all 17,003 rows on every page.
        assert CountingRow.decorated == len(expected)
        assert page.rows == [
            {**row, "entry_authority": False, "mode": "SHADOW",
             "as_of": dict.get(row, "as_of") or STAMP,
             "source": "laboratorio SHADOW · economic_exit_lab"}
            for row in expected
        ]
    assert rows[0]["entry_authority"] is True and rows[0]["mode"] == "UNTRUSTED"


@pytest.mark.parametrize("offset", (0, 17_000, 20_000))
def test_shadow_rows_rejects_malformed_item_even_outside_visible_page(offset):
    rows = [{"identity": f"synthetic-{i}"} for i in range(17_003)]
    rows[16_000] = "not a mapping"
    page = shadow_rows(projection(rows, offset=offset), "exits")
    assert page.rows == [] and page.total is None
    assert page.reason == "DATASET_NOT_PUBLISHED" and page.offset == offset
    assert page.state == "NO_VERIFICADO"


@pytest.mark.parametrize("payload,expected", (
    ({"rows": [], "evaluations": [{"identity": "selected"}]}, ["selected"]),
    ({"rows": [{"identity": "first"}], "evaluations": [{"identity": "ignored"}]}, ["first"]),
    ({"rows": []}, []),
    ([], []),
))
def test_shadow_rows_preserves_dict_payload_choice_and_empty_total(payload, expected):
    page = shadow_rows(projection(payload, kind="event_risk"), "event-risk")
    assert page.state == "AVAILABLE" and page.total == len(expected)
    assert [row["identity"] for row in page.rows] == expected
    assert all(row["source"] == "laboratorio SHADOW · event_risk" for row in page.rows)


@pytest.mark.parametrize("payload", (None, {"rows": {}}, "invalid", [None]))
def test_shadow_rows_invalid_payload_is_not_published(payload):
    page = shadow_rows(projection(payload, kind="event_risk"), "event-risk")
    assert page.reason == "DATASET_NOT_PUBLISHED" and page.rows == []
    assert page.total is None


def test_verified_parked_not_due_does_not_publish_historical_rows_as_live():
    p = projection([{"identity": "past-cut"}], offset=10)
    p.shadow_fresh = False
    p.shadow.update(state="SHADOW_PARKED_NOT_DUE", reason="NO_TRADING_SESSION")
    page = shadow_rows(p, "exits")
    assert page.state == "PARKED_NOT_DUE" and page.reason == "NO_TRADING_SESSION"
    assert page.total is None and page.rows == [] and page.as_of is None
    p.shadow.update(state="NO_VERIFICADO", reason="SHADOW_PARKED_RECEIPT_UNVERIFIED")
    assert shadow_rows(p, "exits").state == "NO_VERIFICADO"
