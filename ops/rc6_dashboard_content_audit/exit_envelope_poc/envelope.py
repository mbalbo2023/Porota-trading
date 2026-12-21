"""Synthetic offline feasibility recommendation; does not grant entry or I/O."""
from __future__ import annotations
from dataclasses import dataclass
from math import ceil

US = 1_000_000
CADENCE = 5 * US  # existing EXIT_POLL_SECONDS contract; not a new threshold
WINDOW = 60 * US
ROUNDS_PER_MINUTE = ceil(WINDOW / CADENCE)


@dataclass(frozen=True, order=True)
class Position:
    ref: str  # unique durable paper_id or explicitly hypothetical ref
    key: tuple[str, str, str, str, str]  # symbol,family,market,currency,settlement
    version: str  # quantity/status/contract digest or state revision


@dataclass(frozen=True)
class Budget:
    observed: int
    expires: int
    owner: str  # same gateway socket/owner identity
    generation: str
    config: str  # fingerprint of rate/window/endpoint/policy config
    portfolio: tuple[Position, ...]
    calls_per_min: int  # current owner-reported rate; never hardcoded
    used_last_minute: int
    protected_non_exit_minute: int  # unique non-overlapping observed reservations
    protected_non_exit_next_round: int  # unspent subset protected next round
    min_interval_us: int  # current physical pacing, converted conservatively
    wait_first_us: int  # remaining next-call wait, verified by owner
    worst_position_calls: int  # cold asset/depth + any proven physical retries
    idle_calls: int  # independently protected control reads, not already counted
    book_max_age_us: int  # actual policy, preserve existing expiry
    max_silence_us: int  # actual broker heartbeat contract
    authenticated: bool
    circuit_closed: bool
    evidence_complete: bool
    global_supervisor_ready: bool
    global_supervisor_heartbeat: int
    all_open_exit_intents_ready: bool


@dataclass(frozen=True)
class Book:
    position: Position
    source_at: int
    received_at: int
    durable_at: int
    expires: int
    exact_verified: bool


@dataclass(frozen=True)
class Round:
    start: int
    end: int
    elapsed_us: int  # monotonic service elapsed, independently recorded
    scope_before: tuple[Position, ...]
    scope_after: tuple[Position, ...]
    owner_before: str
    owner_after: str
    generation_before: str
    generation_after: str
    config: str
    failures: int
    complete: bool
    before_authenticated: bool
    after_authenticated: bool
    circuit_closed_before: bool
    circuit_closed_after: bool
    books: tuple[Book, ...]


@dataclass(frozen=True)
class Series:
    kind: str  # ACTUAL or HYPOTHETICAL_SERVICE_REHEARSAL (never ledger evidence)
    scope: tuple[Position, ...]
    rounds: tuple[Round, ...]
    complete_window: bool  # owner attests no filtered-out failing/missing rounds
    valid_until: int  # independently bound owner/service evidence validity


@dataclass(frozen=True)
class A3Proof:
    scope: tuple[Position, ...]
    exact_sequence_and_clock_verified: bool
    expiry: int
    observed: int
    own_supervisor_ready: bool
    evidence_complete: bool


@dataclass(frozen=True)
class Result:
    status: str
    wire_cap: int | None = None
    exact_series_cap: int | None = None
    max_supervisable: int | None = None
    recommendation: bool = False
    entry_authority: bool = False  # immutable semantic: the PoC never grants entry
    reason: str = ""


def _scope(value):
    if not isinstance(value, tuple) or any(not isinstance(p, Position) or not p.ref or not p.version
              or len(p.key)!=5 or not all(isinstance(x,str) and x for x in p.key) for p in value):
        raise ValueError("INVALID_SCOPE")
    if len({p.ref for p in value}) != len(value):
        raise ValueError("DUPLICATE_POSITION")
    return tuple(sorted(value))


def _positive_int(value, minimum=0):
    if type(value) is not int or value < minimum: raise ValueError("MISSING_OR_INVALID_COUNTER")
    return value


def wire_cap(b: Budget, now: int):
    """Conservative physical envelope, not a promise of serial service time."""
    _scope(b.portfolio)
    for x in (b.observed,b.expires,b.used_last_minute,b.protected_non_exit_minute,
              b.protected_non_exit_next_round,b.wait_first_us,b.idle_calls): _positive_int(x)
    for x in (b.calls_per_min,b.min_interval_us,b.book_max_age_us,b.max_silence_us): _positive_int(x,1)
    _positive_int(b.worst_position_calls,2)  # cold asset and depth; proof may require >2
    if not (b.evidence_complete is True and b.authenticated is True and b.circuit_closed is True
            and b.owner and b.generation and b.config and b.observed <= now <= b.expires):
        raise ValueError("BUDGET_UNVERIFIED_OR_STALE_OR_CIRCUIT")
    if b.protected_non_exit_next_round > b.protected_non_exit_minute:
        raise ValueError("INCONSISTENT_PROTECTED_RESERVATIONS")
    # Do not subtract old EXIT reservations a second time: prospective portfolio
    # replaces that entire demand. Non-EXIT reserves and idle overhead stay funded.
    sustained = max(0, b.calls_per_min-b.protected_non_exit_minute-b.idle_calls)
    rolling = max(0,b.calls_per_min-b.used_last_minute-b.protected_non_exit_next_round-b.idle_calls)
    # Charge one full pacing interval and the initial wait for EACH call in the
    # 5s envelope. Deliberately conservative (does not credit expiry of old calls).
    paced = max(0,(CADENCE-b.wait_first_us)//b.min_interval_us-b.idle_calls)
    max_positions = min(sustained//(ROUNDS_PER_MINUTE*b.worst_position_calls),
                        rolling//b.worst_position_calls,paced//b.worst_position_calls)
    return max_positions


def _round_error(r: Round, expected, b: Budget):
    for value in (r.start,r.end,r.elapsed_us): _positive_int(value)
    if (_scope(r.scope_before)!=expected or _scope(r.scope_after)!=expected): return "PORTFOLIO_CHANGED"
    if ((r.owner_before,r.owner_after,r.generation_before,r.generation_after,r.config)
            != (b.owner,b.owner,b.generation,b.generation,b.config)):
        return "OWNER_GENERATION_OR_CONFIG_CHANGED"
    if not all(x is True for x in (r.before_authenticated,r.after_authenticated,
                                    r.circuit_closed_before,r.circuit_closed_after,r.complete)):
        return "ROUND_INCOMPLETE_OR_CIRCUIT"
    if r.failures != 0 or type(r.failures) is not int: return "FAILED_READS"
    if not (type(r.elapsed_us) is int and 0<=r.elapsed_us<=CADENCE and r.start<=r.end):
        return "DEADLINE"
    mapped = {book.position:book for book in r.books}
    if len(mapped)!=len(r.books) or _scope(tuple(mapped))!=expected: return "COVERAGE_MISMATCH"
    for book in mapped.values():
        for value in (book.source_at,book.received_at,book.durable_at,book.expires): _positive_int(value)
        if not (book.exact_verified is True and r.start<=book.received_at<=book.durable_at<=r.end
                and 0<=book.source_at<=book.received_at): return "BOOK_EVIDENCE_INVALID"
        if (book.expires != min(book.source_at,book.received_at)+b.book_max_age_us
                or r.end>book.expires): return "BOOK_EXPIRY_INVALID_OR_STALE"
    return ""


def series_error(s: Series, kind: str, expected, b: Budget, now: int):
    if s.kind!=kind or _scope(s.scope)!=expected: return "SERIES_SCOPE_OR_KIND_MISMATCH"
    # Measure the existing rolling minute's 12 planned traversals, not a
    # p95, filtered subset or extrapolation from a single faster book.
    if (len(s.rounds)<ROUNDS_PER_MINUTE or s.complete_window is not True
            or not now<=s.valid_until<=b.expires):
        return "SERIES_INCOMPLETE_OR_STALE"
    if s.rounds[-1].start-s.rounds[0].start < (ROUNDS_PER_MINUTE-1)*CADENCE:
        return "SERIES_WINDOW_NOT_COVERED"
    previous=None
    for r in s.rounds:
        if previous is not None and (r.start<previous.end or r.start-previous.start>CADENCE):
            return "SERIES_GAP_OR_OVERLAP"
        if r.end>now: return "FUTURE_RECEIPT"
        error=_round_error(r, expected, b)
        if error:return error
        previous=r
    # Match current real gate's heartbeat + every actual exact book expiration.
    last=s.rounds[-1]
    if now-last.end>b.max_silence_us or any(now>book.expires for book in last.books):
        return "LATEST_ROUND_OR_BOOK_STALE"
    return ""


def evaluate(b: Budget, actual: Series, candidate: Position, now: int,
             *, rehearsal: Series|None=None, current_futures=(), a3_proof: A3Proof|None=None):
    """Return only a feasibility recommendation; preserve global safety gate."""
    try:
        current=_scope(b.portfolio); cap=wire_cap(b,now)
        _positive_int(b.global_supervisor_heartbeat)
        if (b.global_supervisor_ready is not True or b.all_open_exit_intents_ready is not True
                or not 0<=now-b.global_supervisor_heartbeat<=b.max_silence_us):
            return Result("NO_VERIFICADO",cap,reason="GLOBAL_SUPERVISION_UNVERIFIED")
        if any(p.key[2] == "A3" for p in current):
            return Result("NO_VERIFICADO",cap,reason="IOL_SCOPE_INCLUDES_A3")
        why=series_error(actual,"ACTUAL",current,b,now)
        if why:return Result("NO_VERIFICADO",cap,reason=why)
        if len(current)>cap:
            return Result("EXISTING_CAPACITY_BREACH",cap,len(current),None,reason="NO_NEW_POSITIONS; EXIT_PRIORITY; SMALLER_SCOPE_NOT_CERTIFIED")
        if candidate.ref in {p.ref for p in (*current,*current_futures)}:
            return Result("NO_VERIFICADO",cap,reason="DUPLICATE_CANDIDATE_REF")
        if candidate.key[1]=="FUTUROS" and candidate.key[2]=="A3":
            # A3 has independent native source (no IOL wire charge for this
            # candidate). It still cannot bypass the IOL/global supervisor gate.
            expected=_scope((*current_futures,candidate))
            if (not a3_proof or _scope(a3_proof.scope)!=expected
                    or not all(x is True for x in (a3_proof.exact_sequence_and_clock_verified,
                                    a3_proof.own_supervisor_ready,a3_proof.evidence_complete))
                    or not a3_proof.observed<=now<=a3_proof.expiry):
                return Result("NO_VERIFICADO",cap,len(current),min(cap,len(current)),reason="A3_PROOF_REQUIRED")
            return Result("A3_INDEPENDENT_RECOMMENDATION",cap,len(current),min(cap,len(current)),True)
        prospective=_scope((*current,candidate))
        if len(prospective)>cap:
            return Result("WIRE_CAP_REACHED",cap,len(current),min(cap,len(current)),reason="WORST_CASE_WIRE")
        if rehearsal is None:
            return Result("NO_VERIFICADO",cap,len(current),min(cap,len(current)),reason="PROSPECTIVE_SERIES_REQUIRED")
        why=series_error(rehearsal,"HYPOTHETICAL_SERVICE_REHEARSAL",prospective,b,now)
        if why:return Result("NO_VERIFICADO",cap,len(current),min(cap,len(current)),reason=why)
        return Result("RECOMMENDATION_ONLY",cap,len(prospective),min(cap,len(prospective)),True)
    except (ValueError,TypeError,AttributeError,KeyError,IndexError) as exc:
        return Result("NO_VERIFICADO",reason=str(exc))
