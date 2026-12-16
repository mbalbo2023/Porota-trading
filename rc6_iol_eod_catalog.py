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


READ_SECONDS = 2.0
# Keep the existing two seconds across all open handles. Allow at most one
# more such window for parsing identities between them, inside the five
# seconds held back by resume_references for local work.
WALL_SECONDS = 2 * READ_SECONDS


class _ReadConnection(sqlite3.Connection):
    owner = None

    def close(self):
        owner, self.owner = self.owner, None
        try:
            super().close()
        finally:
            if owner is not None:
                owner.remaining -= time.monotonic() - self.opened


class _Reader:
    def __init__(self, database):
        self.path = str(database)
        self.uri = database.as_uri() + "?mode=ro"
        self.deadline = time.monotonic() + WALL_SECONDS
        self.remaining = READ_SECONDS

    def check(self):
        if time.monotonic() >= self.deadline:
            raise sqlite3.OperationalError("EOD_INVENTORY_WALL_LIMIT")
        if self.remaining <= 0:
            raise sqlite3.OperationalError("EOD_INVENTORY_READ_LIMIT")

    def connect(self):
        self.check()
        started = time.monotonic()
        stop = min(self.deadline, started + self.remaining)
        read = sqlite3.connect(self.uri, uri=True, timeout=.2, factory=_ReadConnection)
        read.owner, read.opened = self, started
        try:
            read.row_factory = sqlite3.Row
            read.execute("PRAGMA query_only=ON")
            read.set_progress_handler(lambda: int(time.monotonic() >= stop), 1000)
            return read
        except BaseException:
            read.close()
            raise


def _inventory(database, now, include_candidates, routes, identity_counts):
    reader = _Reader(database)
    try:
        result = _read_inventory(reader, now, include_candidates, routes, identity_counts)
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            # Handles are closed here. Distinguish wall expiry from actual
            # read exhaustion and from an unrelated SQLite interruption.
            reader.check()
        raise
    reader.check()
    return result


def _read_inventory(reader, now, include_candidates, routes, identity_counts):
    from bv_paper_runtime import iol_reference_inventory
    from rc6_iol_market_gateway import iol_gateway_identities
    with closing(reader.connect()) as read:
        present = read.execute("""SELECT 1 FROM sqlite_master
                WHERE type='table' AND name='financial_instrument_catalog'""").fetchone()
        if present:
            present = read.execute("SELECT 1 FROM financial_instrument_catalog LIMIT 1").fetchone()
        # The candidate-only fallback cannot widen a live inventory. Avoid
        # scanning and parsing it when the Gateway supplies the read scope.
        overflow = frozenset()
        if not present and include_candidates:
            overflow = iol_gateway_identities((tuple(row) for row in read.execute("""
                SELECT ticker,instrument_type,market,currency,settlement FROM candidate_identity_v2
                WHERE can_simulate=1 AND status='AVAILABLE' AND market='BYMA'""")), daily_reference=True)
    reader.check()
    if not present:
        return (), overflow
    daily = set()
    scan, references, _ = iol_reference_inventory(reader, now=now, routes=routes, daily_only=daily,
                                                   identity_counts=identity_counts, eod_keys_only=True)
    # A candidate row cannot widen the Gateway's current read scope.
    return scan, references | daily


def _coverage():
    return dict(series=0, observed=0, held=0, deferred=0, unqueried=0, retry_due=0, retry_wait=0,
                next_retry_at=None, reason_counts=Counter(), http_status_counts=Counter(),
                rate_cause_counts=Counter())


def _count(row, record, at):
    row["series"] += 1
    if not record:
        row["unqueried"] += 1
    elif record[1] == "OK":
        row["observed"] += 1
    else:
        deferred = record[1] == "DEFERRED"
        row["deferred" if deferred else "held"] += 1
        row["reason_counts"][record[5] if deferred else record[1]] += 1
        if len(record) > 3 and record[3]:
            row["http_status_counts"][str(record[3])] += 1
        if deferred and record[4]:
            row["rate_cause_counts"][record[4]] += 1
        if aware_datetime(record[2]) <= at:
            row["retry_due"] += 1
        else:
            row["retry_wait"] += 1
            if not row["next_retry_at"] or aware_datetime(record[2]) < aware_datetime(row["next_retry_at"]):
                row["next_retry_at"] = record[2]


def _queue(ranks, retries, cursor, family):
    # With a one-step budget even a large family must give turns to both
    # unseen keys and due retries. Rotate within each lane across restarts.
    lanes = []
    for rows, key in ((ranks, family), (retries, "retry|" + family)):
        labels = [rank[-1] for rank in sorted(rows)]
        last = cursor.get(key)
        if last in labels:
            pivot = labels.index(last) + 1
            labels = labels[pivot:] + labels[:pivot]
        lanes.append(deque(labels))
    retry = bool(cursor.get("retry_next|" + family))
    while any(lanes):
        use = retry if lanes[retry] else not retry
        yield lanes[use].popleft()
        retry = not use


class Catalog:
    def __init__(self, database, at, primary, previous, limit, *, include_candidates=False):
        from rc6_iol_daily_eod import latest_complete_session, digest
        from rc6_iol_market_data import MARKETS
        self.series, self.progress, self.batch = {}, {}, {}
        self.sessions = {}
        self.rollover = previous.get("catalog_rollover")
        self.cursor = dict(previous.get("catalog_cursor", {}))
        self.state = "OBSERVED"
        self.routes, self.identity_counts = Counter(), Counter()
        self.ambiguity_counts = Counter()
        self.conflicts = self.unsupported = 0
        old = previous.get("catalog_progress", {})
        prior = previous.get("catalog_extension", {})
        try:
            scan, keys = _inventory(database, at, include_candidates, self.routes, self.identity_counts)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
            self.state = "UNVERIFIED"
            self.inventory_reason = "EOD_INVENTORY_UNVERIFIED"
            if isinstance(exc, sqlite3.OperationalError):
                if str(exc) in ("EOD_INVENTORY_WALL_LIMIT", "EOD_INVENTORY_READ_LIMIT"):
                    self.inventory_reason = str(exc)
            # Do not reset valid checkpoints just because a read timed out.
            self.progress = old
            self.prior = prior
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

        waiting, retries = defaultdict(list), defaultdict(list)
        for label, contracts in groups.items():
            if len({(k[1], k[3]) for k in contracts}) != 1:
                self.conflicts += 1
                mixed_family = len({k[1] for k in contracts}) > 1
                mixed_currency = len({k[3] for k in contracts}) > 1
                cause = ("AMBIGUOUS_FAMILY_CURRENCY" if mixed_family and mixed_currency else
                         "AMBIGUOUS_FAMILY" if mixed_family else "AMBIGUOUS_CURRENCY")
                self.ambiguity_counts[cause] += 1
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
            # Only local ETF checkpoints could have accepted a pre-close
            # reference under the former 17:00 T+1 clock. Leave unrelated
            # captures, deferrals and the rotation cursor intact.
            scope = [self.sessions[venue], contracts]
            saved = old.get(label)
            if family_key == "BCBA|ETFS":
                fingerprint = digest([*scope, "BYMA_ETF_T1_CLOSE_V2"])
                if saved and saved[1] != "OK" and saved[0] == digest(scope):
                    saved = [fingerprint, *saved[1:]]
            else:
                fingerprint = digest(scope)
            self.series[label] = family_key, fingerprint
            if saved is None and "batch_diagnostic" not in previous:
                # Older receipts kept a deferral only in the most recent
                # batch. Recover that attempt only for the identical series.
                entry = previous.get("entries", {}).get(label, {})
                if (entry.get("state") == "DEFERRED" and entry.get("last_query_at")
                        and prior.get("sessions", {}).get(venue) == self.sessions[venue]
                        and previous.get("targets", {}).get(label, {}).get("keys") == [list(k) for k in contracts]):
                    saved = [fingerprint, "DEFERRED", entry["last_query_at"], None, None, entry["reason"]]
            if saved and saved[0] == fingerprint:
                self.progress[label] = saved
                if saved[1] == "OK" or aware_datetime(saved[2]) > at:
                    continue
            rank = (not any(k in scan for k in contracts), currency != "ARS", label)
            (retries if label in self.progress else waiting)[family_key].append(rank)

        changed = [v for v, day in prior.get("sessions", {}).items()
                   if v in self.sessions and self.sessions[v] != day]
        if changed:
            # A rollover is evidence of an unfinished sweep, not permission to
            # request an older session or use an older bar for the new one.
            counts = {f: {k: r.get(k, 0) for k in ("series", "observed", "held", "deferred", "unqueried")}
                      for f, r in prior.get("by_family", {}).items() if f.split("|")[0] in changed}
            self.rollover = {"sessions": {v: prior["sessions"][v] for v in changed},
                             "by_family": counts, "prior_receipt_sha256": previous.get("receipt_sha256"),
                             "pending": sum(r["series"] - r["observed"] for r in counts.values())}

        queues = {f: deque(_queue(waiting[f], retries[f], self.cursor, f))
                  for f in sorted(set(waiting) | set(retries))}
        order = list(queues)
        last_family = self.cursor.get("last")
        if last_family:
            pivot = bisect_right(order, last_family)
            order = order[pivot:] + order[:pivot]
        partial = self.cursor.get("resume_daily")
        family = self.series[partial][0] if partial in self.progress else None
        if family in queues and partial in queues[family]:
            queues[family].remove(partial)
            queues[family].appendleft(partial)
            order.remove(family)
            order.insert(0, family)
        else:
            self.cursor.pop("resume_daily", None)
        while order and len(self.batch) < limit:
            for family in order:
                if len(self.batch) >= limit:
                    break
                label = queues[family].popleft()
                symbol, market = label.split("|")
                self.batch[label] = dict(symbol=symbol, market=market, required=False,
                                         keys=[list(k) for k in groups[label]])
            order = [k for k in order if queues[k]]

    def checkpoint(self, entries, observed, attempted, at):
        # Store only source record pointers or retry metadata. The immutable
        # capture is kept in the ordinary native record directory. Never use
        # this rotating index to certify a newly required business series.
        if self.state != "OBSERVED":
            return {"catalog_cursor": self.cursor, "catalog_progress": self.progress,
                    "catalog_rollover": self.rollover,
                    "catalog_extension": {**self.prior, "state": self.state,
                                          "inventory_reason": self.inventory_reason}}
        for label in self.batch:
            if label not in attempted and label not in observed:
                continue
            entry = entries.get(label, {})
            family, fingerprint = self.series[label]
            retry = label in self.progress
            if self.cursor.get("resume_daily") == label:
                self.cursor.pop("resume_daily")
            if label in observed:
                self.progress[label] = [fingerprint, "OK", entry["capture_sha256"]]
            elif entry.get("state") == "DEFERRED":
                self.progress[label] = [fingerprint, "DEFERRED", entry.get("retry_after", at.isoformat()),
                                        entry.get("http_status"), entry.get("rate_cause"), entry["reason"]]
                if entry.get("daily_asset_pending"):
                    self.cursor["resume_daily"] = label
            elif entry.get("retry_after"):
                self.progress[label] = [fingerprint, entry["reason"], entry["retry_after"], entry.get("http_status")]
                if "asset_absence_date" in entry:
                    self.progress[label].append(entry["asset_absence_date"])
            else:
                continue
            key = ("retry|" if retry else "") + family
            self.cursor.update({key: label, "last": family, "retry_next|" + family: not retry})
        counts, families = _coverage(), defaultdict(_coverage)
        for label, (family, _) in self.series.items():
            record = self.progress.get(label)
            _count(counts, record, at)
            _count(families[family], record, at)
        ready = sorted(f for f, r in families.items() if r["unqueried"] or r["retry_due"])
        next_family = ready[bisect_right(ready, self.cursor.get("last", "")) % len(ready)] if ready else None
        if "resume_daily" in self.cursor:
            next_family = self.series[self.cursor["resume_daily"]][0]
        return {"catalog_cursor": self.cursor, "catalog_progress": self.progress,
                "catalog_rollover": self.rollover,
                "catalog_extension": {"state": self.state, "ambiguous_series": self.conflicts,
                    "ambiguity_counts": dict(self.ambiguity_counts), "next_family": next_family,
                    "routes": dict(self.routes), "identity_counts": dict(self.identity_counts),
                    "unsupported_keys": self.unsupported, "sessions": self.sessions,
                    **counts, "by_family": dict(sorted(families.items()))}}
