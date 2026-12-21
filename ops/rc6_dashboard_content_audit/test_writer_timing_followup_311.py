import json
from datetime import datetime, timedelta, timezone
from unittest import TestCase
import unittest
from writer_timing_followup_311 import *

OPEN = datetime(2026,12,21,19,50,tzinfo=timezone.utc)
INSTALL = OPEN - timedelta(minutes=2)
END = OPEN + timedelta(minutes=1)
CONFIG = (630,1020,15)
BUSINESS = lambda day: day.weekday() < 5
AUDIT = {2026}


def entry(stage="EQUITY_MARK", begin=OPEN, wait=500000, held=1000000, returned=True, **changes):
    acquisition = None if held is None else begin+timedelta(microseconds=wait)
    finish = begin+timedelta(microseconds=wait+(held or 0))
    log = finish+timedelta(milliseconds=2)
    body = dict(event=EVENT,stage=stage,begin_utc=begin.isoformat(),
                acquired_utc=acquisition.isoformat() if acquisition else None,
                scope_end_utc=finish.isoformat(),begin_wait_us=wait,
                post_acquire_scope_us=held,scope_returned=returned)
    body.update(changes)
    return log.isoformat().replace("+00:00","Z").encode()+b" "+json.dumps(body).encode()

def collect(raw, start=INSTALL, end=END):
    return aggregate(raw,INSTALL,start,end,CONFIG,BUSINESS,AUDIT)


class TestReader(TestCase):
    def test_good_aggregate_and_no_leak(self):
        blob=b"\n".join([b"2026-12-21T19:49:33Z SECRET_RAW_DATA", entry(),
                        entry("EQUITY_MARK",begin=OPEN+timedelta(seconds=3),wait=1200000,held=10000),
                        entry("DAILY_RISK",begin=OPEN+timedelta(seconds=6),wait=800000,held=None,returned=False)])
        out=collect(blob)
        self.assertEqual(out["status"],"OBSERVED")
        self.assertEqual(out["valid_slow_receipts"],3)
        self.assertNotIn("SECRET_RAW_DATA",json.dumps(out))
        scope=next(x for x in out["summary"] if x["stage"]=="EQUITY_MARK")
        self.assertEqual(scope["calendar_phase"],"OPEN")
        self.assertEqual(scope["slow_begin_count"],2)
        self.assertEqual(scope["slow_post_acquire_count"],1)
        self.assertEqual(scope["both_slow_count"],1)
        self.assertEqual(scope["begin_wait"]["p95_ms"],1200)
        fail=next(x for x in out["summary"] if x["stage"]=="DAILY_RISK")
        self.assertEqual(fail["not_acquired_count"],1)
        self.assertEqual(fail["post_acquire_scope"]["n"],0)
    def test_no_events_is_not_no_contention(self):
        self.assertEqual(collect(b"random log")["status"],"NO_VERIFICADO")
    def test_schema_unknown_field_and_malformed_fail_closed(self):
        raw=b"\n".join([entry(raw_payload="TOKEN"),entry(stage=["bad"]),entry(stage="NOPE"),
                        b"2026-12-21T19:51:00Z {"+EVENT.encode()+b" SECRETPAYLOAD"])
        out=collect(raw)
        self.assertEqual(out["status"],"NO_VERIFICADO")
        self.assertEqual(out["rejected_marker_receipts"],4)
        self.assertNotIn("TOKEN",json.dumps(out))
        self.assertNotIn("SECRETPAYLOAD",json.dumps(out))
        self.assertNotIn("NOPE",json.dumps(out))
    def test_preinstall_and_outside_window(self):
        before=entry(begin=INSTALL-timedelta(seconds=.1))
        after=entry(begin=END+timedelta(seconds=2))
        out=collect(before+b"\n"+after)
        self.assertEqual(out["rejection_counts"],{"EVENT_LOG_WINDOW_INVALID":1,"EVENT_PREINSTALL_SCOPE":1})
    def test_duration_boolean_and_failed_acquire_consistency(self):
        out=collect(b"\n".join([entry(begin_wait_us=True),entry(held=None,returned=True),entry(wait=0,held=1)]))
        self.assertEqual(out["rejection_counts"],{"EVENT_ACQUISITION_INVALID":1,"EVENT_DURATION_INVALID":1,"EVENT_THRESHOLD_INVALID":1})
    def test_closed_and_cross_phase(self):
        tclose=OPEN+timedelta(minutes=10)
        cut=tclose+timedelta(seconds=4)
        crossing=entry(begin=tclose-timedelta(seconds=1))
        closed=entry(begin=tclose+timedelta(seconds=1),wait=500000,held=100000)
        out=collect(crossing+b"\n"+closed,end=cut)
        self.assertEqual({x["calendar_phase"] for x in out["summary"]},{"CROSS_PHASE","CLOSED"})
    def test_tail_and_timeline_caps(self):
        raw=b"\n".join([entry()]*TAIL)
        out=collect(raw)
        self.assertTrue(out["tail_may_be_capped"])
        self.assertEqual(len(out["timeline"]),MAX_TIMELINE)
        self.assertEqual(out["timeline_omitted"],TAIL-MAX_TIMELINE)
        with self.assertRaisesRegex(ReadHold,"LOG_LINE_BOUND"):
            collect(raw+b"\n"+entry())
        with self.assertRaisesRegex(ReadHold,"LOG_BYTE_BOUND"):
            collect(b"x"*(MAX_BYTES+1))
    def test_calendar_configuration_and_unknown_year(self):
        self.assertEqual(clock_bounds(["PASSWORD=do-not-emit"]),CONFIG)
        with self.assertRaisesRegex(ReadHold,"SESSION_CONFIG_UNVERIFIED"):
            clock_bounds(["MARKET_CLOSE_HOUR=17","MARKET_CLOSE_HOUR=17"])
        self.assertEqual(phase_of(OPEN.replace(year=2027),CONFIG,BUSINESS,AUDIT),"NO_VERIFICADO")
    def test_clock_order_and_strict_json(self):
        row=entry(scope_end_utc=INSTALL.isoformat())
        malformed=entry().replace(b'"event":',b'"event":"duplicate","event":',1)
        self.assertEqual(collect(row+b"\n"+malformed)["rejection_counts"],
                         {"EVENT_CLOCK_INVALID":1,"EVENT_FORMAT_INVALID":1})

if __name__=="__main__":
    unittest.main()
