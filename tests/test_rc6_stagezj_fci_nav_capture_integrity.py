"""Exact fresh FCI NAV and canonical date integrity; no broker, no ledger write."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
import os
import unittest

import rc6_fund_nav_history as nav
import rc6_cafci_fci_reference as cafci

AT = datetime.fromisoformat("2026-12-08T14:00:00-03:00")
SYMBOL = "MOCKFCI"
CURRENCY = "ARS"
ASSET = {"symbol":SYMBOL,"type":"FCI","market":"BCBA","currency":CURRENCY,"description":"Synthetic local FCI"}
DAY1 = date(2026,12,4)
DAY2 = date(2026,12,7)


@contextmanager
def artifact_context(module=nav):
    override=os.getenv("POROTA_STAGEZJ_TEST_ARTIFACT_ROOT")
    if not override:
        yield
        return
    root=Path(override)
    from contextlib import ExitStack
    with ExitStack() as stack:
        for name,relative in (("ARCHIVE_FILE","reference_data/financial/fci_iol_history_20261205.json"),
                              ("TERMS_FILE","reference_data/financial/fci_cafci_terms_20261204.json"),
                              ("IOL_REDEMPTION_FILE","reference_data/financial/fci_iol_redemption_20261205.json")):
            stack.enter_context(patch.object(module,name,root/relative))
        stack.enter_context(patch.object(cafci,"FCI_COMPARISON_FILE",root/"docs/audit/RC6_FCI_IOL_CAFCI_2026-12-05.json"))
        for fn in (module._frozen_native_rows,module.frozen_native_assets,module.frozen_histories,cafci.dated_iol_fund_comparison):
            fn.cache_clear()
        try:
            yield
        finally:
            for fn in (module._frozen_native_rows,module.frozen_native_assets,module.frozen_histories,cafci.dated_iol_fund_comparison):
                fn.cache_clear()


def bar(day,value):
    when=datetime.fromisoformat(day.isoformat()+"T12:00:00-03:00")
    return {"timestamp":int(when.timestamp()),"datetime":when.isoformat(),"close":value}


def capture(rows,start=DAY1,end=DAY2,at=AT,*,module=nav,asset=ASSET):
    raw={"symbol":asset["symbol"],"market":"BCBA","currency":asset["currency"],"total_bars":len(rows),"bars":rows}
    return module.market_capture(asset, raw, start, end, received_at=at)


class CaptureIntegrity(unittest.TestCase):
    def setUp(self):
        self.enterContext(artifact_context())
        self.base=capture([bar(DAY1,"10.25"),bar(DAY2,"10.50")])

    def test_current_selector_rejects_alias_instead_of_lexicographic_older_nav(self):
        key1=DAY1.isoformat();key2=DAY2.isoformat()
        self.assertEqual(nav.latest_eligible_nav(self.base["marks"],AT)["valuation_date"],key2)
        for alias in ("2026-W49-5","20261204"):
            with self.subTest(alias=alias):
                self.assertEqual(date.fromisoformat(alias),DAY1)
                wrong=deepcopy(self.base)
                old=wrong["marks"].pop(key1)
                old["valuation_date"]=alias
                old["reference"]=old["reference"].replace(key1,alias)
                wrong["marks"][alias]=old
                for boundary,fn in (("cache",lambda:nav.observed_history(wrong,SYMBOL,CURRENCY,AT)),
                                    ("selector",lambda:nav.latest_eligible_nav(wrong["marks"],AT)),
                                    ("due",lambda:nav.daily_read_due(wrong,AT))):
                    with self.subTest(boundary=boundary):
                        with self.assertRaisesRegex(ValueError,"FCI_DAILY_NAV_PROVENANCE_INVALID"):
                            fn()

    def test_fresh_capture_requires_exact_count_and_window(self):
        empty=capture([],DAY2,DAY2)
        # This shape is legal for a retained cache after a newer empty poll,
        # but not as the fresh response itself.
        replay={**empty,"marks":deepcopy(self.base["marks"])}
        # Same valid count/selection but exchange day outside request.
        single=capture([bar(DAY2,"10.50")],DAY2,DAY2)
        forged={**single,"marks":{DAY1.isoformat():deepcopy(self.base["marks"][DAY1.isoformat()])}}
        for reason,value in (("count",replay),("window",forged)):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(ValueError,"FCI_DAILY_HISTORY_WINDOW_OR_COUNT_INVALID"):
                    nav.merge_history({},value)

    def test_fresh_capture_requires_receipt_digest_and_knowledge_clock(self):
        for field,new in (("reference","b"*64+":"+SYMBOL+":"+DAY2.isoformat()),
                          ("known_at",(AT-timedelta(hours=1)).isoformat())):
            with self.subTest(field=field):
                wrong=deepcopy(self.base)
                wrong["marks"][DAY2.isoformat()][field]=new
                with self.assertRaisesRegex(ValueError,"FCI_DAILY_HISTORY_CAPTURE_INVALID"):
                    nav.merge_history({},wrong)

    def test_fresh_capture_cannot_supply_retained_conflict_marker(self):
        wrong=deepcopy(self.base)
        wrong["marks"][DAY2.isoformat()].update(conflict_known_at=AT.isoformat(),
                        conflicting_reference="b"*64+":"+SYMBOL+":"+DAY2.isoformat())
        with self.assertRaisesRegex(ValueError,"FCI_DAILY_HISTORY_CAPTURE_INVALID"):
            nav.merge_history({},wrong)

    def test_retained_cache_empty_poll_and_repeat_do_not_redate_known_nav(self):
        early=capture([bar(DAY1,"10.25"),bar(DAY2,"10.50")],at=AT-timedelta(hours=2))
        original=deepcopy(early)
        empty=capture([],DAY2,DAY2,at=AT-timedelta(hours=1))
        retained=nav.merge_history(early,empty)
        self.assertEqual(retained["marks"],early["marks"])
        marks=nav.observed_history(retained,SYMBOL,CURRENCY,AT)
        self.assertEqual(nav.latest_eligible_nav(marks,AT)["known_at"],early["last_read_at"])
        self.assertFalse(nav.daily_read_due(retained,AT))
        merged=nav.merge_history(retained,self.base)
        self.assertEqual(merged["marks"],early["marks"])
        self.assertEqual(early,original)
        self.assertEqual(merged["last_read_at"],AT.isoformat())

    def test_real_archive_conflict_and_later_revision_remain_hold_at_cutoff(self):
        # Actual SHA-verified frozen class and archive row are pinned support.
        asset={"symbol":"IOLCAMA","type":"FCI","market":"BCBA","currency":"ARS","description":"IOL Cash Management"}
        pinned=nav.frozen_histories()["IOLCAMA"][DAY1.isoformat()]
        self.assertEqual(pinned["nav"],"12.815083")
        first=capture([bar(DAY1,"12.815083")],DAY1,DAY1,at=AT-timedelta(hours=2),asset=asset)
        base=nav.merge_history({},first)
        self.assertEqual(nav.observed_history(base,"IOLCAMA","ARS",AT)[DAY1.isoformat()]["nav"],"12.815083")
        fresh=capture([bar(DAY1,"12.915083")],DAY1,DAY1,asset=asset)
        merged=nav.merge_history(base,fresh)
        self.assertEqual(merged["marks"][DAY1.isoformat()]["conflict_known_at"],AT.isoformat())
        self.assertNotIn(DAY1.isoformat(),nav.observed_history(merged,"IOLCAMA","ARS",AT))
        # If first native read itself disagrees with the archive, its original
        # mark is retained only as negative evidence.
        conflict=nav.merge_history({},fresh)
        self.assertEqual(conflict["marks"][DAY1.isoformat()]["conflicting_reference"],pinned["reference"])
        self.assertFalse(nav.observed_history(conflict,"IOLCAMA","ARS",AT))

if __name__=="__main__":
    unittest.main(verbosity=2)
