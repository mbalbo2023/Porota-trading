"""Receipt lifetimes and allocator work cannot change SHADOW native clocks."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import weakref

import rc6_paper_selection_contract as contract
import rc6_paper_selection_reader as reader
from rc6_shadow_runtime import live_learning, worker as runtime

OPEN = datetime(2026, 10, 5, 13, 30, tzinfo=timezone.utc)


class Payload(dict):
    pass


class ShadowIdleResidencyTests(unittest.TestCase):
    def test_open_receipt_retry_releases_payload_and_preserves_one_second_capture(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            publication = root / contract.FILE
            publication.write_text('first')
            now = [0]
            refs, reads, advanced, published, waits, legacy, trims = ([] for _ in range(7))

            def payload(**kwargs):
                value = Payload(**kwargs, large=bytearray(1024 * 1024))
                refs.append(weakref.ref(value))
                return value

            def read(_root, *, as_of, include_schedule):
                self.assertEqual(as_of, OPEN+timedelta(seconds=now[0]))
                self.assertTrue(include_schedule)
                reads.append(now[0])
                if now[0] == 0:
                    return payload(schedule=payload(state='STARTED'))
                if now[0] == 1:
                    return payload(schedule=payload(state='NO_VERIFICADO', reason='PAPER_PLANNED_UNVERIFIED'))
                return payload(schedule=payload(state='COMPLETE'))

            def advance(_worker, selection, *, clock, stop):
                self.assertEqual(selection['schedule']['state'], 'COMPLETE')
                self.assertEqual(clock(), OPEN+timedelta(seconds=now[0]))
                self.assertFalse(stop.is_set())
                advanced.append(now[0])
                return payload(status='DEFERRED_STATUS_UNAVAILABLE' if now[0] == 2 else 'DEFERRED_CAPTURED')

            def publish(_worker, result, *, clock, phase, selection):
                self.assertEqual(phase, 'OPEN')
                self.assertEqual(result['status'], 'DEFERRED_CAPTURED')
                published.append(now[0])
                if now[0] == 61:
                    # Existing cursor semantics: a status sink failure after
                    # successful capture does not reconsume the same token.
                    raise OSError('fixture')

            def assert_released():
                self.assertTrue(all(ref() is None for ref in refs))

            def trim():
                assert_released()
                trims.append(now[0])
                return {}

            instance = SimpleNamespace(market_provider='IOL_REST',
                _continue_legacy_cases=lambda at: legacy.append(at),
                tick=lambda *_a, **_kw: self.fail('full native tick forbidden'))

            class Stop:
                def is_set(self):
                    return now[0] >= 65
                def wait(self, seconds):
                    assert_released()
                    waits.append(seconds)
                    now[0] += 1
                    if now[0] == 61:
                        publication.write_text('second token (changed size)')

            with patch.object(runtime, 'ShadowRuntime', return_value=instance), \
                 patch.object(runtime.os, 'nice'), \
                 patch.object(runtime.time, 'monotonic', side_effect=lambda: now[0]), \
                 patch.object(runtime, 'release_idle_heap', side_effect=trim), \
                 patch.object(contract, 'root', return_value=root), \
                 patch.object(reader, 'read_paper_operational_selection', side_effect=read), \
                 patch.object(live_learning, 'strict_downstream', return_value=True), \
                 patch.object(live_learning, 'advance_from_paper', advance), \
                 patch.object(live_learning, 'publish_deferred_status', publish):
                # Real replacement functions must not retain receipt args.
                runtime.run_worker(root/'paper.db', Stop(),
                    clock_fn=lambda:OPEN+timedelta(seconds=now[0]), downstream_paper=True)
            self.assertEqual(reads, [0, 1, 2, 3, 61])
            self.assertEqual(advanced, [2, 3, 61])
            self.assertEqual(published, [3, 61])
            self.assertEqual(waits, [1]*65)
            self.assertEqual(trims, [0, 60])
            self.assertEqual(legacy, [OPEN+timedelta(seconds=s) for s in (0,30,60)])

    def test_started_receipt_does_not_reset_retry_deadline(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root/contract.FILE).write_text('same token')
            now = [0]
            advanced = []
            cursor = runtime._PaperPublicationCursor()
            with patch.object(contract, 'root', return_value=root), \
                 patch.object(reader, 'read_paper_operational_selection', return_value={'schedule':{'state':'STARTED'}}), \
                 patch.object(runtime.time, 'monotonic', side_effect=lambda: now[0]), \
                 patch.object(live_learning, 'strict_downstream', return_value=True), \
                 patch.object(live_learning, 'advance_from_paper', lambda *_a, **_kw: advanced.append(now[0]) or {'status':'UNVERIFIED'}), \
                 patch.object(live_learning, 'publish_deferred_status', lambda *_a, **_kw: None):
                for seconds in (0, runtime.POLL_SECONDS-1, runtime.POLL_SECONDS, runtime.POLL_SECONDS+1):
                    now[0] = seconds
                    cursor.capture(None, root/'paper.db', OPEN, lambda:OPEN, None)
            self.assertEqual(advanced, [runtime.POLL_SECONDS])

    def test_native_wait_trim_once_without_provider_or_closed_work(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            # A3 is in its native session before BYMA spot preopen; no CLOSED
            # replay nor PAPER selector can be started by this waiting role.
            native_at = datetime(2026, 12, 23, 12, 47, tzinfo=timezone.utc)
            self.assertEqual(runtime.session_context(native_at)['phase'], 'CLOSED')
            self.assertFalse(runtime.downstream_learning_closed(native_at))
            waits, trims = [], []
            instance = SimpleNamespace(market_provider='IOL_REST',
                tick=lambda *_a, **_kw: self.fail('full tick forbidden'))
            class Stop:
                def is_set(self):
                    return len(waits)>=4
                def wait(self, seconds):
                    waits.append(seconds)
            with patch.object(runtime, 'ShadowRuntime', return_value=instance), \
                 patch.object(runtime.os, 'nice'), \
                 patch.object(runtime.time, 'monotonic', side_effect=lambda: len(waits)*runtime.POLL_SECONDS), \
                 patch.object(runtime, 'release_idle_heap', side_effect=lambda: trims.append(len(waits)) or {}), \
                 patch.object(reader, 'read_paper_operational_selection', side_effect=AssertionError('PAPER read forbidden')):
                runtime.run_worker(root/'paper.db', Stop(), clock_fn=lambda:native_at, downstream_paper=True)
            self.assertEqual(waits, [runtime.POLL_SECONDS]*4)
            self.assertEqual(trims, []) # no analytical worker constructed


    def test_deferred_receipt_released_before_wait_and_boundary_not_redated(self):
        for crossed in (False, True):
            with self.subTest(crossed=crossed), TemporaryDirectory() as temp:
                root = Path(temp)
                closed_at = datetime(2026, 12, 23, 21, 23, tzinfo=timezone.utc)
                self.assertTrue(runtime.downstream_learning_closed(closed_at))
                now = [closed_at]
                refs, waits, trims, publications = [], [], [], []
                instance = SimpleNamespace(market_provider='IOL_REST',
                    tick=lambda *_a, **_kw: self.fail('active replay owns cursor'))

                def progress(*_args, **_kwargs):
                    article = Payload(active=True, status='DEFERRED_ACTIVE',
                                      results=bytearray(1024*1024))
                    refs.append(weakref.ref(article))
                    if crossed:
                        now[0] = datetime(2026,12,28,13,30,tzinfo=timezone.utc)
                    return article

                def publish(_worker, result, *, clock, phase):
                    self.assertFalse(crossed, 'CLOSED receipt must not be redated')
                    self.assertEqual(phase, 'CLOSED')
                    self.assertEqual(result['status'], 'DEFERRED_ACTIVE')
                    publications.append(clock())

                def trim():
                    self.assertIsNone(refs[0]())
                    trims.append(True)
                    return {}

                test = self
                class Stop:
                    def is_set(self):
                        return bool(waits)
                    def wait(self, seconds):
                        test.assertIsNone(refs[0]())
                        waits.append(seconds)

                with patch.object(runtime, 'ShadowRuntime', return_value=instance), \
                     patch.object(runtime.os, 'nice'), \
                     patch.object(runtime, 'release_idle_heap', trim), \
                     patch.object(live_learning, '_deferred_root_exists', return_value=True), \
                     patch.object(live_learning, 'progress_deferred_close', progress), \
                     patch.object(live_learning, 'publish_deferred_status', publish):
                    runtime.run_worker(root/'paper.db', Stop(), clock_fn=lambda:now[0], downstream_paper=True)
                self.assertEqual(waits, [1 if crossed else runtime.POLL_SECONDS])
                self.assertEqual(publications, [] if crossed else [closed_at])
                self.assertEqual(trims, [True])


if __name__ == '__main__':
    unittest.main()
