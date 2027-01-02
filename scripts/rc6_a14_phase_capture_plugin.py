"""REVIEW-ONLY evidence component for a future independent A14/P1 producer.

Observes a pinned pytest's native reports. No REST, selector, workflow, release
or authority code. Caller MUST separately pin this code, isolate the runner
from candidate control, supply the approved exact collection and validate exit.
A valid output records what this plugin observed, not independent authority.
"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import weakref
from xml.etree import ElementTree as ET

MAX_JSON = 32 * 1024**2
MAX_JUNIT = 64 * 1024**2
MAX_NODES = 50_000
MAX_EVENTS = 300_000
MAX_SUBTESTS = 10_000
PINNED_PYTEST = '9.1.1'
PHASES = ('setup', 'call', 'teardown')
OUTCOMES = ('passed', 'failed', 'skipped')
PROTOCOL = 'EXACT_PHASES_AND_NATIVE_SUBTESTS_V1'


class Hold(ValueError):
    pass


def need(ok, reason):
    if not ok:
        raise Hold('A14_CAPTURE_' + reason)


def fields(row, keys):
    return type(row) is dict and set(row) == set(keys)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode('ascii')


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def hex64(value):
    return (type(value) is str and re.fullmatch('[a-f0-9]{64}', value) is not None
            and value != '0' * 64)


def valid_nodeid(value):
    need(type(value) is str and value.isprintable() and
         0 < len(value.encode('utf-8')) <= 4096 and '::' in value, 'NODEID')
    path = value.partition('::')[0]
    need(re.fullmatch(r'tests/[A-Za-z0-9_./-]+\.py', path) is not None and
         all(part not in ('', '.', '..') for part in path.split('/')), 'NODE_PATH')
    return value


def node_set(nodes):
    need(type(nodes) is list and 0 < len(nodes) <= MAX_NODES, 'NODE_COUNT')
    clean = [valid_nodeid(x) for x in nodes]
    need(len(clean) == len(set(clean)), 'NODE_DUPLICATE')
    return set(clean)


class CapturePlugin:
    """Use once per independently locked subprocess; private capture only."""

    def __init__(self, report_path):
        import pytest
        from _pytest.reports import TestReport
        from _pytest.subtests import SubtestReport

        need(pytest.__version__ == PINNED_PYTEST, 'PYTEST_VERSION')
        self._parent_type = TestReport
        self._subtest_type = SubtestReport
        self._path = Path(report_path)
        self._collected = []
        self._selected = []
        self._events = []
        self._deselected = 0
        self._collect_errors = 0
        self._unexpected = 0
        self._ordinals = defaultdict(int)
        self._report_objects = {}
        self._finished = False

    def _add(self, event):
        need(len(self._events) < MAX_EVENTS, 'EVENT_LIMIT')
        self._events.append(event)

    def pytest_itemcollected(self, item):
        need(len(self._collected) < MAX_NODES, 'COLLECT_LIMIT')
        self._collected.append(valid_nodeid(item.nodeid))

    def pytest_collection_finish(self, session):
        need(not self._selected and len(session.items) <= MAX_NODES, 'SELECTION')
        self._selected = [valid_nodeid(i.nodeid) for i in session.items]

    def pytest_deselected(self, items):
        self._deselected += len(items)

    def pytest_collectreport(self, report):
        if report.failed or report.skipped:
            self._collect_errors += 1

    def pytest_runtest_logstart(self, nodeid, location):
        self._add({'kind': 'start', 'nodeid': valid_nodeid(nodeid)})

    def pytest_runtest_logfinish(self, nodeid, location):
        self._add({'kind': 'finish', 'nodeid': valid_nodeid(nodeid)})

    def pytest_runtest_logreport(self, report):
        if type(report) not in (self._parent_type, self._subtest_type):
            self._unexpected += 1
            return
        # Detect a repeated invocation with the same live report object without
        # retaining private report/traceback data. Different genuine subtests
        # may have identical context; ordinal keeps their identity distinct.
        ref = self._report_objects.get(id(report))
        if ref is not None and ref() is report:
            self._unexpected += 1
            return
        self._report_objects[id(report)] = weakref.ref(report)
        node = valid_nodeid(report.nodeid)
        need(type(report.when) is str and report.when in PHASES and
             type(report.outcome) is str and report.outcome in OUTCOMES, 'REPORT')
        row = {'nodeid': node, 'phase': report.when,
               'outcome': report.outcome, 'xfail': hasattr(report, 'wasxfail')}
        if type(report) is self._parent_type:
            row['kind'] = 'parent'
        else:
            row['kind'] = 'subtest'
            context = report.context
            # Native pytest has already converted kwargs to safe repr strings.
            # Do not retain, write or print messages or parameter values.
            need((context.msg is None or type(context.msg) is str) and
                 type(context.kwargs) is dict and
                 all(type(k) is str and type(v) is str
                     for k, v in context.kwargs.items()), 'SUBTEST_CONTEXT')
            context_bytes = canonical({'msg': context.msg, 'kwargs': context.kwargs})
            need(len(context_bytes) <= 128 * 1024, 'SUBTEST_CONTEXT_LIMIT')
            self._ordinals[node] += 1
            need(self._ordinals[node] <= MAX_SUBTESTS, 'SUBTEST_LIMIT')
            row['ordinal'] = self._ordinals[node]
            row['context_sha256'] = hashlib.sha256(context_bytes).hexdigest()
        self._add(row)

    def pytest_sessionfinish(self, session, exitstatus):
        need(not self._finished, 'SESSION_DUPLICATE')
        self._finished = True
        value = {'schema': 'rc6.a14.private-native-phase-capture.v1',
                 'pytest_version': PINNED_PYTEST,
                 'collected': self._collected, 'selected': self._selected,
                 'events': self._events, 'deselected': self._deselected,
                 'collect_errors': self._collect_errors,
                 'unexpected_reports': self._unexpected, 'exit_code': int(exitstatus)}
        raw = canonical(value)
        need(len(raw) <= MAX_JSON, 'CAPTURE_LIMIT')
        parent = self._path.parent
        info = parent.lstat()
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and
             stat.S_IMODE(info.st_mode) == 0o700 and
             not any(p.is_symlink() for p in (parent, *parent.parents)), 'PRIVATE_DIRECTORY')
        fd = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                     os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())


def read_capture(raw):
    need(type(raw) is bytes and 0 < len(raw) <= MAX_JSON, 'CAPTURE_BYTES')
    def pairs(items):
        result = {}
        for key, value in items:
            need(key not in result, 'JSON_DUPLICATE')
            result[key] = value
        return result
    def bad(_):
        raise Hold('A14_CAPTURE_JSON_NONFINITE')
    try:
        result = json.loads(raw, object_pairs_hook=pairs, parse_constant=bad)
        need(canonical(result) == raw, 'CAPTURE_CANONICAL')
        return result
    except Hold:
        raise
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise Hold('A14_CAPTURE_JSON_INVALID') from None


def verify_junit_counts(junit_raw, *, parent_count, subtest_count):
    """Independent pytest JUnit accounting, not full identity attestation.

    First-party pytest 9.1.1 JUnit reports successful native subtests in its
    tests counter, but emits only the parent testcase elements. This catches
    simple lost/invented logreport events without publishing private XML.
    """
    need(type(junit_raw) is bytes and 0 < len(junit_raw) <= MAX_JUNIT and
         b'<!DOCTYPE' not in junit_raw.upper() and b'<!ENTITY' not in junit_raw.upper(),
         'JUNIT_BYTES')
    try:
        root = ET.fromstring(junit_raw)
        need(root.tag == 'testsuite' or (root.tag == 'testsuites' and
             len(root) == 1 and root[0].tag == 'testsuite'), 'JUNIT_SHAPE')
        suite = root if root.tag == 'testsuite' else root[0]
        need(all(suite.get(k) == '0' for k in ('errors','failures','skipped')) and
             suite.get('tests') == str(parent_count + subtest_count), 'JUNIT_TOTAL')
        cases = list(suite.iter('testcase'))
        direct_cases = [case for case in suite if case.tag == 'testcase']
        need(len(cases) == parent_count and len(direct_cases) == parent_count
             and not any(tag.tag in ('error','failure','skipped')
                         for tag in suite.iter()), 'JUNIT_PARENT_COUNT')
    except Hold:
        raise
    except (ET.ParseError, ValueError, TypeError, RecursionError, OverflowError):
        raise Hold('A14_CAPTURE_JUNIT_INVALID') from None


def reduce_capture(raw, *, junit_raw, expected_nodes, subprocess_exit, historical):
    """Match approved node identities and native parent/subtest observations.

    Historical outputs retain only hashed full node identities. Current
    outputs include ONLY the caller-approved exact IDs (the external receipt
    schema includes current nodeid). No raw context, test trace or stdout.
    This neither validates the caller's roster nor authenticates the producer.
    """
    need(type(subprocess_exit) is int and subprocess_exit == 0 and
         type(historical) is bool, 'PROCESS_EXIT')
    expected = node_set(expected_nodes)
    value = read_capture(raw)
    need(fields(value, ('schema','pytest_version','collected','selected','events',
                       'deselected','collect_errors','unexpected_reports','exit_code')) and
         value['schema'] == 'rc6.a14.private-native-phase-capture.v1' and
         value['pytest_version'] == PINNED_PYTEST and
         all(type(value[k]) is int and value[k] == 0 for k in
             ('deselected','collect_errors','unexpected_reports','exit_code')),
         'COLLECTION_OR_PROCESS')
    need(node_set(value['collected']) == node_set(value['selected']) == expected,
         'COLLECTION_MISMATCH')
    events = value['events']
    need(type(events) is list and 0 < len(events) <= MAX_EVENTS, 'EVENT_COUNT')
    done = {}
    active = None
    phases = None
    subtests = None
    for event in events:
        need(type(event) is dict and event.get('kind') in
             ('start','finish','parent','subtest'), 'EVENT_SHAPE')
        kind = event['kind']
        node = event.get('nodeid')
        need(type(node) is str and node in expected, 'EVENT_IDENTITY')
        if kind == 'start':
            need(fields(event, ('kind','nodeid')) and active is None and node not in done,
                 'START')
            active, phases, subtests = node, {}, []
            continue
        need(active == node, 'ACTIVE_NODE')
        if kind == 'finish':
            need(fields(event, ('kind','nodeid')) and tuple(phases) == PHASES, 'FINISH')
            done[node] = (phases, subtests)
            active = None
            continue
        extra = ('ordinal', 'context_sha256') if kind == 'subtest' else ()
        need(fields(event, ('kind','nodeid','phase','outcome','xfail',*extra)) and
             type(event['phase']) is str and event['phase'] in PHASES and
             type(event['outcome']) is str and event['outcome'] == 'passed' and
             event['xfail'] is False, 'NONPASS_OR_BAD_REPORT')
        outcome = {'outcome': 'passed', 'xfail': False}
        if kind == 'parent':
            need(event['phase'] not in phases and len(phases) < len(PHASES) and
                 event['phase'] == PHASES[len(phases)], 'PARENT_PHASE')
            phases[event['phase']] = outcome
        else:
            need(len(phases) < len(PHASES) and type(event['ordinal']) is int and
                 event['ordinal'] == len(subtests) + 1 <= MAX_SUBTESTS and
                 hex64(event['context_sha256']), 'SUBTEST_ORDINAL')
            sh = digest({'schema': 'rc6.a14.native-subtest-identity.v1',
                         'node_sha256': digest(node), 'phase': event['phase'],
                         'ordinal': event['ordinal'],
                         'context_sha256': event['context_sha256']})
            subtests.append({'subtest_sha256': sh, **outcome})
    need(active is None and set(done) == expected, 'EXECUTION_INCOMPLETE')
    verify_junit_counts(junit_raw, parent_count=len(done),
                        subtest_count=sum(len(s) for _,s in done.values()))
    rows, census, phase_rows, subtest_rows = [], [], [], []
    for node in sorted(done, key=digest):
        h = digest(node)
        base = node.split('[', 1)[0]
        p, s = done[node]
        row = {'node_sha256': h, 'base': base, 'phases': p, 'subtests': s}
        if not historical:
            row['nodeid'] = node
        rows.append(row)
        census.append({'base': base, 'node_sha256': h})
        phase_rows.extend({'node_sha256': h,'phase': phase,**p[phase]} for phase in PHASES)
        subtest_rows.extend({'node_sha256': h,**sv} for sv in s)
    need(len({row['node_sha256'] for row in rows}) == len(rows), 'NODE_HASH_DUPLICATE')
    return {'nodes': rows, 'node_census_sha256': digest(census),
            'phase_sha256': digest(phase_rows), 'subtests_sha256': digest(subtest_rows),
            'process_exit_code': 0, 'state': 'OBSERVED_ALL_PHASES_PASS',
            'failed_or_skipped': [], 'capture_protocol': PROTOCOL,
            'additional_log_failures': []}
