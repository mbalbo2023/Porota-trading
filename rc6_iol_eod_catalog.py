"""Rotate optional EOD references inside the existing collector budget.

The gateway still checks its live read scope and the provider asset. Neither a
catalog hint nor this coverage index authorizes a trade or supplies bar data.
"""
from bisect import bisect_right
from collections import Counter, defaultdict, deque
from contextlib import closing
import sqlite3
import time

from bs_instrument_contracts import aware_datetime


class _Reader:
    def __init__(self, database):
        self.path = str(database)
        self.uri = database.as_uri() + "?mode=ro"
        self.deadline = time.monotonic() + 2

    def connect(self):
        read = sqlite3.connect(self.uri, uri=True, timeout=.2)
        read.row_factory = sqlite3.Row
        read.execute("PRAGMA query_only=ON")
        read.set_progress_handler(lambda: int(time.monotonic() > self.deadline), 1000)
        return read


def _inventory(database, now, include_candidates, routes):
    from bv_paper_runtime import iol_reference_inventory
    from rc6_iol_market_gateway import iol_gateway_identities
    reader = _Reader(database)
    with closing(reader.connect()) as read:
        overflow = frozenset()
        if include_candidates:
            overflow = iol_gateway_identities((tuple(row) for row in read.execute("""
                SELECT ticker,instrument_type,market,currency,settlement FROM candidate_identity_v2
                WHERE can_simulate=1 AND status='AVAILABLE' AND market='BYMA'""")), daily_reference=True)
        if not read.execute("""SELECT 1 FROM sqlite_master
                WHERE type='table' AND name='financial_instrument_catalog'""").fetchone():
            return (), overflow
        if not read.execute("SELECT 1 FROM financial_instrument_catalog LIMIT 1").fetchone():
            return (), overflow
    daily = set()
    scan, references, _ = iol_reference_inventory(reader, now=now, routes=routes, daily_only=daily)
    # A candidate row cannot widen the Gateway's current read scope.
    return scan, references | daily


class Catalog:
    def __init__(self, database, at, primary, previous, limit, *, include_candidates=False):
        from rc6_iol_daily_eod import latest_complete_session, digest
        from rc6_iol_market_data import MARKETS
        self.series, self.progress, self.batch = {}, {}, {}
        self.sessions = {}
        self.cursor = dict(previous.get("catalog_cursor", {}))
        self.state = "OBSERVED"
        self.routes = Counter()
        self.conflicts = self.unsupported = 0
        try:
            scan, keys = _inventory(database, at, include_candidates, self.routes)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
            self.state = "UNVERIFIED"
            return
        groups = defaultdict(list)
        for key in sorted(keys):
            symbol, family, market, currency, term = key
            venue = MARKETS[market]
            if venue != "BCBA" and (family not in {"ACCIONES", "ETFS"} or currency != "USD"):
                self.unsupported += 1
                continue
            label = symbol + "|" + venue
            if label not in primary:
                groups[label].append(key)

        waiting = defaultdict(list)
        old = previous.get("catalog_progress", {})
        for label, contracts in groups.items():
            if len({(k[1], k[3]) for k in contracts}) != 1:
                self.conflicts += 1
                continue
            symbol, family, market, currency, _ = contracts[0]
            venue = MARKETS[market]
            try:
                if venue not in self.sessions:
                    self.sessions[venue] = latest_complete_session(at, venue).isoformat()
            except ValueError:
                self.unsupported += 1
                continue
            family_key = venue + "|" + family
            fingerprint = digest([self.sessions[venue], contracts])
            self.series[label] = family_key, fingerprint
            saved = old.get(label)
            if saved and saved[0] == fingerprint:
                self.progress[label] = saved
                if saved[1] == "OK" or aware_datetime(saved[2]) > at:
                    continue
            # An unseen series precedes a retry. Within each family prefer
            # scan keys, then local denomination. A cursor survives a new day.
            rank = (label in self.progress, not any(k in scan for k in contracts), currency != "ARS", label)
            waiting[family_key].append(rank)

        queues = {}
        for family, ranks in sorted(waiting.items()):
            labels = [rank[-1] for rank in sorted(ranks)]
            last = self.cursor.get(family)
            if last in labels:
                pivot = labels.index(last) + 1
                labels = labels[pivot:] + labels[:pivot]
            queues[family] = deque(labels)
        order = list(queues)
        last_family = self.cursor.get("last")
        if last_family:
            pivot = bisect_right(order, last_family)
            order = order[pivot:] + order[:pivot]
        while order and len(self.batch) < limit:
            for family in order:
                if len(self.batch) >= limit:
                    break
                label = queues[family].popleft()
                symbol, market = label.split("|")
                self.batch[label] = dict(symbol=symbol, market=market, required=False,
                                         keys=[list(k) for k in groups[label]])
            order = [k for k in order if queues[k]]

    def checkpoint(self, entries, observed):
        # Store only source record pointers or retry metadata. The immutable
        # capture is kept in the ordinary native record directory. Never use
        # this rotating index to certify a newly required business series.
        for label in self.batch:
            entry = entries.get(label, {})
            family, fingerprint = self.series[label]
            if label in observed:
                self.progress[label] = [fingerprint, "OK", entry["capture_sha256"]]
            elif entry.get("retry_after"):
                self.progress[label] = [fingerprint, entry["reason"], entry["retry_after"]]
            else:
                continue
            self.cursor.update({family: label, "last": family})
        counts, successes, held = Counter(), Counter(), Counter()
        for label, (family, _) in self.series.items():
            counts[family] += 1
            if label in self.progress:
                if self.progress[label][1] == "OK":
                    successes[family] += 1
                else:
                    held[family] += 1
        return {"catalog_cursor": self.cursor, "catalog_progress": self.progress,
                "catalog_extension": {"state": self.state, "ambiguous_series": self.conflicts,
                    "routes": dict(self.routes),
                    "unsupported_keys": self.unsupported, "sessions": self.sessions,
                    "series": len(self.series), "observed": sum(successes.values()), "held": sum(held.values()),
                    "unqueried": len(self.series)-len(self.progress), "by_family": {
                        f: {"series": n, "observed": successes[f], "held": held[f],
                            "unqueried": n-successes[f]-held[f]} for f, n in sorted(counts.items())}}}
