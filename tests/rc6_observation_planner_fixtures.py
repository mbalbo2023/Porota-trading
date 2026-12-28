"""Pure observation planner fixtures; no alternate runtime executable."""
from datetime import datetime,timedelta,timezone
from rc6_dynamic_universe.common import digest,identity
from rc6_dynamic_universe.orchestrator import EnginePolicy,UniverseOrchestrator
from tests.test_rc6_dynamic_tradeability import instrument

OPEN = datetime(2026, 10, 5, 13, 30, tzinfo=timezone.utc)
POLICY = EnginePolicy(warmup_samples=3)


def catalog(count=12):
    return [{**instrument(f'S{i}'), 'status': 'AVAILABLE', 'capability': 'READY_PAPER_SPOT'} for i in range(count)]


def capacity(at=OPEN, limit=8, config='capacity-v1'):
    return {'status': 'SHADOW_RECOMMENDATION', 'safe_limit': limit,
            'configuration_fingerprint': config, 'evidence_digest': 'test-evidence',
            'slots_by_endpoint': {'intraday': limit, 'book': limit},
            'generated_at': at.isoformat(), 'expires_at': (OPEN+timedelta(hours=6)).isoformat()}


def frozen(assets, tradeable=True):
    payload = {'cutoff': '2026-10-02T20:00:00+00:00', 'frozen_at': (OPEN-timedelta(minutes=15)).isoformat(),
               'session_open': OPEN.isoformat(), 'capacity_fingerprint': 'capacity-v1',
               'rows': [{'identity': identity(a), 'tradeable': tradeable, 'tradeability_score': 1-i*.01,
                         'rank': i+1, 'components': {}, 'reason_codes': ['LOW_ACTIVITY']} for i,a in enumerate(assets)]}
    return {'payload': payload, 'digest': digest(payload)}


def obs(asset, at, *, source='PPI_MARKETDATA_INTRADAY', endpoint='intraday', confirmed=True):
    return {'identity': identity(asset), 'source': source, 'endpoint': endpoint,
            'source_at': at.isoformat(), 'received_at': at.isoformat(), 'useful': True,
            'intraday_confirmed': confirmed, 'book_at': at.isoformat(), 'book_useful': True}


def plan(assets, at=OPEN, previous=None, observations=(), events=(), opened=(), cap=None, freeze=None, policy=POLICY, phase='OPEN'):
    return UniverseOrchestrator(assets, policy=policy).plan(at=at, session_open=OPEN,
        frozen=freeze or frozen(assets), capacity=cap or capacity(at), previous=previous,
        observations=observations, events=events, opened=opened, phase=phase)
