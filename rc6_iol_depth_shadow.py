"""Non-authoritative depth observations on already active market sockets.

The only output is counts.  Never expose a price, position or receipt to
the broker.  The EXIT owner still reads and verifies its own REST book.
"""
from collections import Counter
from datetime import timezone
from threading import Lock
from time import monotonic

from bs_instrument_contracts import aware_datetime, decimal_value


def _levels(values):
    if not isinstance(values, list) or not 2 <= len(values) <= 10:
        raise ValueError
    levels = {"BID": {}, "OFFER": {}}
    for row in values:
        side = levels[row["T"]]
        rank = row["N"]
        if type(rank) is not int or rank in side or not 1 <= rank <= 5:
            raise ValueError
        side[rank] = tuple(decimal_value(row[k], k, positive=True) for k in ("P", "X"))
    for kind, side in levels.items():
        prices = [side[i][0] for i in range(1, len(side) + 1)]
        if not prices or prices != sorted(set(prices), reverse=kind == "BID"):
            raise ValueError
    if levels["BID"][1][0] > levels["OFFER"][1][0]:
        raise ValueError
    return levels["BID"][1], levels["OFFER"][1]


class DepthShadow:
    """One acknowledged B subscription per socket, scoped to an open position."""

    def __init__(self, timer=monotonic):
        self._lock = Lock()
        self._timer = timer
        self._waiting = {}
        self._generation = 0
        self._connected_at = timer()
        self._scope = {}
        self._slots = {}
        self._acked = set()
        self._latest = {}
        self._disabled = False
        self._stats = Counter()

    def track(self, bindings):
        # A retired wire may immediately reappear with a different identity.
        with self._lock:
            self._scope = {wire: self._scope[wire] if wire in self._scope and self._scope[wire][0] == key
                           else (key, object()) for wire, key in bindings.items()}
            now = self._timer()
            covered = self._covered()
            self._waiting = {ref: self._waiting.get(ref, now)
                             for _, ref in self._scope.values() if ref not in covered}
            for slot, ticket in self._slots.items():
                if not self._valid(ticket):
                    self._acked.discard(slot)
                    self._latest.pop(slot, None)

    def _covered(self):
        return {self._slots[s][1][1] for s, (_, top, _) in self._latest.items() if top is not None}

    def _valid(self, ticket):
        return not self._disabled and self._scope.get(ticket[0]) == ticket[1]

    def reset(self):
        with self._lock:
            # Session boundaries invalidate every sample and all its comparisons.
            self._generation += 1
            self._connected_at = self._timer()
            self._waiting = {ref: self._connected_at for _, ref in self._scope.values()}
            self._stats.clear()
            self._slots.clear()
            self._acked.clear()
            self._latest.clear()
            self._disabled = False

    def close(self, slot):
        with self._lock:
            if slot in self._slots and self._valid(self._slots[slot]) and slot in self._latest:
                self._waiting.setdefault(self._slots[slot][1][1], self._timer())
                self._stats["disconnect_gaps"] += 1
            self._slots.pop(slot, None)
            self._acked.discard(slot)
            self._latest.pop(slot, None)

    def target(self, slot):
        with self._lock:
            old = self._slots.get(slot)
            if old is not None:
                return old if self._valid(old) else None
            if self._disabled or not self._scope:
                return None
            # Don't issue another subscribe before the previous socket releases it.
            used = {ticket[0] for ticket in self._slots.values()}
            wire = min(self._scope.keys() - used, default=None)
            if wire:
                self._stats["requests"] += 1
                self._slots[slot] = (wire, self._scope[wire])
                return self._slots[slot]

    def acknowledge(self, slot, ticket):
        with self._lock:
            if ticket is not None and self._slots.get(slot) == ticket and self._valid(ticket):
                self._acked.add(slot)
                self._stats["acks"] += 1

    def disable(self, action="subscription"):
        with self._lock:
            self._disabled = True
            for _, ref in self._scope.values():
                self._waiting.setdefault(ref, self._timer())
            self._acked.clear()
            self._latest.clear()
            self._stats["subscription_errors"] += 1
            if action in ("subscribe", "unsubscribe"):
                self._stats[action + "_errors"] += 1

    def record(self, slot, message, received):
        with self._lock:
            if slot not in self._acked:
                self._stats["late_frames" if self._disabled else "unacknowledged_frames"] += 1
                return
            try:
                data = message["msg"]
                if (message["type"], message["code"]) != ("B", 200):
                    raise ValueError
                if tuple(data[k] for k in ("S", "M", "T")) != self._slots[slot][0]:
                    raise ValueError
                at = aware_datetime(data["D"]).astimezone(timezone.utc)
                if at > received:
                    raise ValueError
                top = _levels(data["V"])
                prior = self._latest.get(slot)
                ref = self._slots[slot][1][1]
                if prior and at < prior[0]:
                    raise ValueError
                if prior and at == prior[0]:
                    if top != prior[1]:
                        self._latest[slot] = (at, None, received)
                        self._waiting.setdefault(ref, self._timer())
                        self._stats["conflicts"] += 1
                    else:
                        self._stats["repeats"] += 1
                    return
                started = self._waiting.pop(ref, None)
                if started is not None:
                    gap = max(0, round((self._timer() - started) * 1000))
                    self._stats["covered_intervals"] += 1
                    self._stats["last_wait_ms"] = gap
                    self._stats["max_wait_ms"] = max(self._stats["max_wait_ms"], gap)
                    self._stats.setdefault("first_book_ms", gap)
                self._latest[slot] = (at, top, received)
                self._stats["updates"] += 1
            except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError, OverflowError):
                self._stats["invalid"] += 1

    def compare(self, identity, payload, received, *, asset=None):
        """Compare at the native REST receipt. Never backdate a later frame."""
        with self._lock:
            for slot, (stamp, top, arrived) in self._latest.items():
                ticket = self._slots[slot]
                wire, (key, _) = ticket
                generation = self._generation
                if key == identity and top is not None and arrived <= received:
                    break
            else:
                self._stats["absent"] += 1
                return
        try:
            from rc6_iol_market_data import _best_level, validate_asset_identity
            if (payload["symbol"], payload["market"], payload["settlement_term"]) != wire:
                raise ValueError
            origin = aware_datetime(payload["last_updated"])
            native = identity[3]
            if native in ("USD_MEP", "USD_CCL") and asset is not None:
                # Same evidence as the market reader, without trusting a
                # generic USD label to identify the settlement venue.
                validate_asset_identity(asset, identity)
                native = asset["currency"]
            if origin > received or payload.get("currency") not in (None, native):
                raise ValueError
            actual = (_best_level(payload["bids"], bid=True), _best_level(payload["asks"], bid=False))
            if actual[0][0] > actual[1][0]:
                raise ValueError
        except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError, RuntimeError, OverflowError):
            with self._lock:
                if generation == self._generation:
                    self._stats["rest_invalid"] += 1
            return
        with self._lock:
            if (generation != self._generation or self._slots.get(slot) != ticket
                    or self._latest.get(slot) != (stamp, top, arrived) or not self._valid(ticket)):
                return
            for side, native, observed in zip(("bid", "ask"), actual, top):
                for field, n, o in zip(("price", "size"), native, observed):
                    self._stats[side + "_" + field + ("_equal" if n == o else "_different")] += 1
            self._stats["same_top" if actual == top else "different_top"] += 1
            self._stats["newer" if stamp > origin else "older" if stamp < origin else "same_origin"] += 1
            if (received - origin).total_seconds() > 120 >= (received - stamp).total_seconds():
                self._stats["newer_within_120"] += 1

    def metrics(self):
        with self._lock:
            now = self._timer()
            return {"target": len(self._scope), "acknowledged": len(self._acked),
                    "generation": self._generation, "generation_ms": max(0, round((now - self._connected_at)*1000)),
                    "pending": len(self._waiting),
                    "oldest_wait_ms": max(0, round((now - min(self._waiting.values(), default=now))*1000)),
                    "observed": sum(x[1] is not None for x in self._latest.values()),
                    "disabled": int(self._disabled), **self._stats}
