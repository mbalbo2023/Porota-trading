"""Post-cutover radar never reuses retired provider execution hints."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest
from rc6_paper_selector_core import PaperSelectionCore
from rc6_dynamic_universe.common import digest

UTC = timezone.utc
CUT = datetime(2027, 1, 4, 14, 20, tzinfo=UTC)
PRE = datetime(2026, 12, 24, 14, 20, tzinfo=UTC)
IDENTITY = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
OTHER = ("YPFD", "ACCIONES", "BYMA", "ARS", "A-24HS")

def obs(source, when, *, identity=IDENTITY, is_trade=True, endpoint="current", trades=None):
    fields = {"price": 100.0, "spread_bps": 2.0}
    if trades is not None:
        fields["trades"] = trades
    return {"identity": identity, "source": source, "source_at": when.isoformat(),
            "received_at": when.isoformat(), "useful": True, "endpoint": endpoint,
            "is_trade": is_trade, "fields": fields, "entry_authority": False}

class RadarRetirement(unittest.TestCase):
    def radar(self, observations, old, at=CUT):
        # Actual production implementation, no mocked method, trade DB, or external provider.
        return PaperSelectionCore._radar(type("TestCore", (), {"row_limit":200})(),
                                        observations, old, at, at-timedelta(minutes=20))

    def test_retired_current_rows_cannot_seed_radar(self):
        for source in ("PPI_MARKETDATA_CURRENT", "PPI_API", "PPI_WEB", "PPI_CATALOG:legacy", "ppi"):
            with self.subTest(source=source):
                result = self.radar([obs(source, CUT)], {})
                self.assertEqual(result["points"], [])
                self.assertEqual(result["counters"], {})
                self.assertEqual(result["last_trade"], {})

    def test_persisted_points_and_counter_lineage_fail_closed(self):
        stale = obs("PPI_MARKETDATA_CURRENT", CUT-timedelta(minutes=1), trades=99)
        native_old = obs("IOL_REST", CUT-timedelta(minutes=2), trades=98)
        old = {"points":[stale, native_old], "counters":{digest(IDENTITY):99},
               "last_trade":{digest(IDENTITY):stale["source_at"]}}
        preserved = deepcopy(old)
        result = self.radar([obs("IOL_REST", CUT)], old)
        self.assertEqual(old, preserved, "historical input/checkpoint bytes are not modified")
        self.assertTrue(all(p["source"] == "IOL_REST" for p in result["points"]))
        # Discard derived count without native-only lineage, not original prices/spread.
        older, latest = sorted(result["points"], key=lambda p:p["source_at"])
        self.assertEqual(older["fields"], {"price":100.0, "spread_bps":2.0})
        self.assertEqual(latest["fields"]["trades"], 1)
        self.assertEqual(result["counters"], {digest(IDENTITY):1})

    def test_byma_complement_never_contributes_native_trade_counter(self):
        iol = obs("IOL_REST", CUT-timedelta(seconds=2))
        public = obs("BYMA_PUBLIC_SCRAPER", CUT, identity=OTHER, trades=42, endpoint="radar")
        result = self.radar([iol, public], {})
        self.assertEqual({p["source"] for p in result["points"]}, {"IOL_REST","BYMA_PUBLIC_SCRAPER"})
        self.assertEqual(result["counters"], {digest(IDENTITY):1})
        byma = next(p for p in result["points"] if p["source"] == "BYMA_PUBLIC_SCRAPER")
        self.assertNotIn("trades", byma["fields"])
        self.assertNotIn(digest(OTHER), result["last_trade"])

    def test_malformed_retired_point_not_parsed(self):
        old = {"points":[{"source":"PPI_MARKETDATA_CURRENT","source_at":"not-a-date"}],
               "counters":{}, "last_trade":{}}
        result = self.radar([], old)
        self.assertEqual(result["points"], [])

    def test_native_checkpoint_continuity_and_repeat(self):
        previous = self.radar([obs("IOL_REST", CUT-timedelta(seconds=1))], {})
        result = self.radar([obs("IOL_REST", CUT-timedelta(seconds=1)), obs("IOL_REST", CUT)], previous)
        self.assertEqual(result["counters"], {digest(IDENTITY):2})
        self.assertEqual(len(result["points"]),2)
        self.assertEqual(sorted(p["fields"]["trades"] for p in result["points"]), [1,2])

    def test_native_generation_does_not_reuse_pre_cutover_event_state(self):
        core = type("TestCore", (), {"configuration":"a"*64})()
        capacity = {"fingerprint":"b"*64}
        historical = digest({"runtime":core.configuration, "capacity_policy":capacity["fingerprint"],
            "entry_signal_lab":"rc6.runtime-entry-signals.v1",
            "operational_funnel":"rc6.prospective-operational-funnel.v1"})
        self.assertEqual(PaperSelectionCore._runtime_configuration(core, PRE, capacity), historical)
        current = PaperSelectionCore._runtime_configuration(core, CUT, capacity)
        self.assertNotEqual(current, historical)
        self.assertEqual(PaperSelectionCore._runtime_configuration(core, CUT+timedelta(seconds=30), capacity), current)

    def test_historical_pre_cutover_semantics_unchanged(self):
        old = obs("PPI_MARKETDATA_CURRENT", PRE-timedelta(seconds=1))
        result = self.radar([old], {}, at=PRE)
        self.assertEqual(result["counters"], {digest(IDENTITY):1})
        self.assertEqual(result["points"][0]["source"], "PPI_MARKETDATA_CURRENT")

if __name__ == "__main__":
    unittest.main()
