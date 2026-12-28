"""Synthetic HOT samples and closed PAPER runtime used by EOD regressions."""
from datetime import datetime
from decimal import Decimal

import pytest

from bl_candle_engine import Bar, CandleArchive, Series, init_schema
from cv_history_store_adapter_hf6 import HistoricalStore

NOW = datetime.fromisoformat('2026-10-16T20:20:00+00:00')


@pytest.fixture
def source(tmp_path):
    store=HistoricalStore(str(tmp_path/'hot.db'))
    init_schema(store)
    with store.connect() as c:
        c.executescript('''CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER,session_state TEXT,heartbeat_at TEXT);
        CREATE TABLE paper_positions(status TEXT);''')
        c.execute('INSERT INTO observer_state VALUES(1,?,?,?,?)',('PRODUCTION_PAPER',0,'MARKET_CLOSED',NOW.isoformat()))
    return store


def sample(store,currency='ARS',settlement='CI',price='100',known=None):
    s=Series('GGAL','ACCIONES','BYMA',currency,settlement,'1m','PRODUCTION_PAPER_SNAPSHOTS',
             'RAW','OBSERVED_NOMINAL_PRICE','TRADE_SAMPLES','UNKNOWN')
    b=Bar('2026-10-16T14:00:00+00:00',*[Decimal(price)]*4,samples=1,quality='SAMPLED')
    CandleArchive(store).put(s,b,known_at=known or '2026-10-16T14:01:00+00:00')
