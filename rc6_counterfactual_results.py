"""Closed-session profile observations. Reads never load or rescore live signals.

A native receipt is authoritative, even if invalid. Only a missing receipt can
be reconstructed. The alternative P&L covers the *same* verified closed lots
or abstaining from those lots, never a new trade, fill or portfolio replay.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

from cg_paper_workspace import checked_path, database_path, identity_from_connection
from rc6_shadow_profiles import (ENTRY_RECEIPT, SIGNAL_BASIS, freeze_at_decision,
                                 frozen_profiles, policy_parameters, profile_scope_error,
                                 deferred_status, materialize_deferred)

RULES = "rc6.entry-profile-results.v1"
SCHEMA = """
CREATE TABLE IF NOT EXISTS profile_result_cuts(
 id INTEGER PRIMARY KEY, closure_id INTEGER NOT NULL, revision INTEGER NOT NULL,
 manifest TEXT NOT NULL, rules TEXT NOT NULL, parameter_hash TEXT NOT NULL,
 published_at TEXT NOT NULL, release_sha TEXT, parameters TEXT NOT NULL,
 comparable INTEGER NOT NULL, native INTEGER NOT NULL, excluded TEXT NOT NULL, summary TEXT NOT NULL,
 FOREIGN KEY(closure_id,revision) REFERENCES close_revisions(closure_id,revision),
 UNIQUE(closure_id,revision,manifest,rules,parameter_hash));
CREATE TABLE IF NOT EXISTS profile_result_rows(
 cut_id INTEGER NOT NULL REFERENCES profile_result_cuts(id), decision_key TEXT NOT NULL,
 decision_at TEXT NOT NULL, engine TEXT NOT NULL, origin TEXT NOT NULL, observed_action TEXT NOT NULL,
 veto TEXT, followup TEXT NOT NULL, paper_id TEXT, closed_at TEXT, close_reason TEXT, net_pnl TEXT,
 balanced TEXT NOT NULL, aggressive TEXT NOT NULL, conservative TEXT NOT NULL,
 balanced_reason TEXT, aggressive_reason TEXT, conservative_reason TEXT,
 PRIMARY KEY(cut_id,decision_key)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS profile_result_order ON profile_result_rows(
 cut_id,(net_pnl IS NOT NULL) DESC,decision_at DESC,decision_key);
"""
LABELS = ("balanced", "aggressive", "conservative")
ENGINES = {"SCALPING_BASELINE": "SCALPING", "SPOT_MOMENTUM_BASELINE": "SPOT"}


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _parameters():
    from cf_intraday_scalping import INTRADAY_SOURCE_MAX_AGE_SECONDS
    from rc6_counterfactual_close import PROFILE_LABELS
    return {"rules": RULES, "mode": "SHADOW", "entry_authority": False,
            "profiles": {v: policy_parameters(k) for k, v in PROFILE_LABELS.items()},
            "scalping_reconstruction": {
                "version": "SCALPING_HF3_NATIVE_V2", "samples": 15, "window_minutes": 45,
                "min_net_margin": os.getenv("PAPER_SCALPING_MIN_NET_MARGIN", "0.005"),
                "max_spread": os.getenv("PAPER_SCALPING_MAX_SPREAD", "0.005"),
                "score_threshold": os.getenv("PAPER_SCALPING_SCORE_THRESHOLD", "0.68"),
                "source_max_age_seconds": INTRADAY_SOURCE_MAX_AGE_SECONDS}}


def _signal(raw, at, config):
    from rc6_counterfactual_close import _classify, _validate_decision, PROFILE_LABELS
    from rc6_decision_evidence_report import _safe_json
    payload = _safe_json(raw["payload_json"])
    kind, issue = _classify(payload, raw)
    if issue or kind != "DECISION":
        return None, issue or kind
    symbol, issue = _validate_decision(payload, raw, at)
    if issue or (issue := profile_scope_error(payload)):
        return None, issue
    engine = ENGINES.get((payload.get("runtime") or {}).get("strategy_id"))
    if not engine:
        return None, "NATIVE_STRATEGY_UNVERIFIED"
    original = payload["inputs_used"]
    deferred = deferred_status(payload)
    if deferred is not None:
        if deferred != "DEFERRED_UNTIL_POSTCLOSE":
            return None, deferred
        try:
            receipt = frozen_profiles(materialize_deferred(payload, at))
        except (ValueError, TypeError, KeyError):
            return None, "DEFERRED_PROFILE_INPUT_INVALID"
        # This is a closed-session reconstruction from an exact frozen manifest.
        origin = "RECONSTRUCTED"
    elif ENTRY_RECEIPT in original:
        origin = "NATIVE"
        receipt = frozen_profiles(payload)
        if not receipt:
            return None, "NATIVE_PROFILE_RECEIPT_INVALID"
    else:
        origin = "RECONSTRUCTED"
        # Keep the originally hashed payload intact for the admission link.
        copy = dict(payload, inputs_used=dict(original), decision=dict(payload["decision"]))
        if engine == "SCALPING" and copy["decision"].get("symbol") is None:
            # _validate_decision already authenticated the five-part key.
            copy["decision"]["symbol"] = symbol
        freeze_at_decision(copy, scalping_config=config)
        receipt = frozen_profiles(copy)
        if not receipt:
            return None, "RECONSTRUCTION_INPUT_UNVERIFIED"
    if receipt.get("comparison_basis") != SIGNAL_BASIS:
        return None, "SIGNAL_BASIS_UNVERIFIED"
    profiles = {label: receipt["profiles"][name] for name, label in PROFILE_LABELS.items()}
    for profile in profiles.values():
        if profile["state"] != "VERIFIED":
            return None, str(profile.get("reason") or "ENTRY_EVIDENCE_INSUFFICIENT")[:128]
    if receipt.get("observed_action") not in ("BUY", "BUY_CANDIDATE", "HOLD"):
        return None, "OBSERVED_SIGNAL_MISSING"
    return (payload, receipt, profiles, engine, origin), None


def _row(read, out, raw, signal, at, *, strict_interrupt=False):
    from rc6_counterfactual_close import _clock, factual_followup
    payload, receipt, profiles, engine, origin = signal
    follow = factual_followup(read, payload, at, manifest=out, strict_interrupt=strict_interrupt)
    closed = follow["state"] == "PAPER_CLOSED"
    if closed and (follow["currency"] != payload["quote_used"]["currency"]
                   or _clock(follow["closed_at"]) > at or not Decimal(follow["net_pnl"]).is_finite()):
        follow, closed = {"state": "PAPER_LEDGER_UNVERIFIED"}, False
    veto = next((str(v)[:180] for v in (receipt.get("scanner_veto"), receipt.get("first_veto"),
                  receipt.get("signal_veto"), receipt.get("fixed_veto"), follow.get("reason")) if v), None)
    return (raw["decision_key"], _clock(payload["decision_at"]).isoformat(timespec="microseconds"),
            engine, origin, receipt["observed_action"], veto, follow["state"], follow.get("paper_id"),
            follow.get("closed_at"), follow.get("close_reason"), str(follow["net_pnl"]) if closed else None,
            *(profiles[k]["action"] for k in LABELS), *(profiles[k]["reason"][:240] for k in LABELS))


class _Money:
    def __init__(self):
        self.value = None

    def step(self, value):
        if value is not None:
            self.value = (self.value or Decimal(0)) + Decimal(value)

    def finalize(self):
        return str(self.value) if self.value is not None else None


def _summary(c, relation, args):
    # Compare the decision-stage signal, not the later PAPER veto. Monetary
    # effects use exact decimals, never combine currencies, and remain NULL
    # without an observed, closed and reconciled position.
    c.create_aggregate("profile_money", 1, _Money)
    union = " UNION ALL ".join(f"SELECT *, '{key}' AS profile,{key} AS choice FROM signals" for key in LABELS)
    totals = c.execute(f"""WITH signals AS (
        SELECT r.engine,e.currency,r.origin,r.observed_action,r.followup,r.net_pnl,
               r.balanced,r.aggressive,r.conservative FROM {relation}
        ), variants AS ({union})
        SELECT engine,profile,currency,count(*) AS n,
            sum(origin='NATIVE') AS native, sum(origin='RECONSTRUCTED') AS reconstructed,
            sum(choice='CANDIDATE_OPEN') AS candidates,sum(choice='HOLD') AS holds,0 AS insufficient,
            sum((choice='HOLD')<>(observed_action='HOLD')) AS different,
            sum(observed_action!='HOLD') AS factual_candidates,
            sum(followup IN ('PAPER_CLOSED','PAPER_OPEN_AT_CUT')) AS factual_opened,
            sum(net_pnl IS NOT NULL) AS closed,
            sum(net_pnl IS NOT NULL AND choice='HOLD') AS abstained,
            sum(choice='CANDIDATE_OPEN' AND followup IN
                ('NO_ENTRY_SIGNAL','NO_PAPER_ENTRY','PAPER_BLOCKED','SCALPING_PROMOTION_RECORDED')) AS no_fill,
            sum(followup IN ('PAPER_ADMISSION_UNVERIFIED','PAPER_LEDGER_UNVERIFIED')) AS unverified,
            profile_money(net_pnl) AS factual_net,
            profile_money(CASE WHEN net_pnl IS NULL THEN NULL WHEN choice='HOLD' THEN '0' ELSE net_pnl END) AS scenario_net
        FROM variants GROUP BY engine,profile,currency ORDER BY engine,profile,currency""", args)
    result = []
    for row in totals:
        item = dict(row)
        item["delta_net"] = (str(Decimal(item["scenario_net"]) - Decimal(item["factual_net"]))
                             if item["closed"] else None)
        result.append(item)
    return result


RELATION = """profile_result_rows r JOIN evidence e ON e.closure_id=? AND e.decision_key=r.decision_key
              WHERE r.cut_id=?"""


def materialize_cut(read, out, cut, at, *, budget):
    """Attach a separate immutable result set to a verified manifest, once."""
    from rc6_counterfactual_close import (BATCH, MAX_INPUT_BYTES, CONSERVATIVE_RULES, SnapshotError, CloseBudgetError)
    if cut["rules"] != CONSERVATIVE_RULES:
        return
    params = _parameters()
    encoded = _json(params)
    digest = sha256(encoded.encode()).hexdigest()
    key = (cut["id"], cut["revision"], cut["manifest"], RULES, digest)
    if out.execute("""SELECT 1 FROM profile_result_cuts WHERE closure_id=? AND revision=? AND manifest=?
            AND rules=? AND parameter_hash=?""", key).fetchone():
        return
    cut_id = out.execute("""INSERT INTO profile_result_cuts
        (closure_id,revision,manifest,rules,parameter_hash,published_at,release_sha,parameters,
         comparable,native,excluded,summary) VALUES(?,?,?,?,?,?,?,?,0,0,'{}','[]')""",
        (*key, at.isoformat(timespec="microseconds"), os.getenv("POROTA_BUILD_SHA"), encoded)).lastrowid
    excluded = Counter()
    source_rows = out.execute("""SELECT i.k,i.stamp,i.h,e.kind,e.reason FROM input_cut i JOIN evidence e
               ON e.closure_id=? AND e.decision_key=i.k ORDER BY i.k""", (cut["id"],))
    while batch := source_rows.fetchmany(BATCH):
        budget.check("PROFILE_RESULTS")
        # Rejected rows were already classified in the hash-verified close.
        # Avoid loading their payloads again. Scalping without a live profile
        # is a reconstruction candidate, not a blanket exclusion.
        needed = []
        for item in batch:
            if item["kind"] == "DECISION" and item["reason"] in (
                    "FROZEN_FACTUAL_DECISION", "SCALPING_ENTRY_PROFILE_NOT_APPLICABLE"):
                needed.append(item)
            else:
                excluded[item["reason"] or item["kind"]] += 1
        if not needed:
            continue
        placeholders = ",".join("?" for _ in needed)
        with budget.reading("SOURCE_DECISION_PAYLOADS"):
            with closing(read.execute(f"""SELECT decision_key,captured_at,payload_sha256,
                    CASE WHEN length(CAST(payload_json AS BLOB))<=? THEN payload_json END AS payload_json
                    FROM decision_evidence_snapshots WHERE decision_key IN ({placeholders})""",
                    [MAX_INPUT_BYTES, *(z["k"] for z in needed)])) as cursor:
                bodies = {r["decision_key"]:r for r in cursor}
        pending = []
        for item in needed:
            raw = bodies.get(item["k"])
            if not raw or raw["captured_at"] != item["stamp"] or raw["payload_sha256"] != item["h"]:
                raise SnapshotError("IMMUTABLE_DECISION_DIVERGED")
            try:
                budget.check("PROFILE_RESULTS")
                signal, error = _signal(raw, at, params["scalping_reconstruction"])
                if error:
                    excluded[error] += 1
                    continue
                with budget.reading("SOURCE_FACTUAL_FOLLOWUP"):
                    pending.append((cut_id, *_row(read, out, raw, signal, at, strict_interrupt=True)))
            except CloseBudgetError:
                raise
            except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError):
                excluded["PROFILE_EVIDENCE_INVALID"] += 1
        out.executemany("INSERT INTO profile_result_rows VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", pending)
    # Never count a disputed PAPER lot twice or choose a winner between keys.
    out.execute("""UPDATE profile_result_rows SET paper_id=NULL,followup='PAPER_LEDGER_UNVERIFIED',
        closed_at=NULL,close_reason=NULL,net_pnl=NULL WHERE cut_id=? AND paper_id IN (
          SELECT paper_id FROM profile_result_rows WHERE cut_id=? AND paper_id IS NOT NULL
          GROUP BY paper_id HAVING count(*)>1)""", (cut_id,cut_id))
    n, native = out.execute("""SELECT count(*),coalesce(sum(origin='NATIVE'),0)
        FROM profile_result_rows WHERE cut_id=?""", (cut_id,)).fetchone()
    summary = _summary(out, RELATION, (cut["id"], cut_id))
    if n + sum(excluded.values()) != cut["inspected"] or sum(r["n"] for r in summary) != n * len(LABELS):
        raise SnapshotError("PROFILE_RESULT_TOTAL_MISMATCH")
    with budget.reading("SOURCE_IDENTITY_RECHECK"):
        still_dataset = identity_from_connection(read)["dataset_id"]
    if still_dataset != cut["dataset"]:
        raise SnapshotError("PAPER_SOURCE_REPLACED")
    out.execute("""UPDATE profile_result_cuts SET comparable=?,native=?,excluded=?,summary=? WHERE id=?""",
                (n, native, _json(excluded), _json(summary), cut_id))


def read_page(*, as_of, offset=0, limit=10, db_path=None, root=None, session=None,
              filters=None, revision=None, manifest=None, source_connection=None):
    """Read one committed cut. Only the workspace identity is consulted on the source."""
    from rc6_counterfactual_close import DB_NAME, _clock, _reports, CONSERVATIVE_RULES
    empty = dict(state="NO_VERIFICADO", reason="La rueda todavía no tiene resultados publicados.",
                 session=None, as_of=None, rules=RULES, manifest=None, revision=None, dataset=None,
                 release_sha=None, parameters={}, inspected=None, total=None, comparable=None,
                 excluded={}, native=None, reconstructed=None, summary=[], rows=[], entry_authority=False)
    try:
        source = Path(db_path).absolute() if db_path is not None else database_path()
        path = _reports(source, root) / DB_NAME
        if not path.is_file():
            return empty
        if session and date.fromisoformat(session).isoformat() != session:
            raise ValueError("SESSION_INVALID")
        cutoff = _clock(as_of).isoformat(timespec="microseconds")
        source = checked_path(source)
        info = source.stat()
        if source_connection is not None:
            attached = {r[1]: r[2] for r in source_connection.execute("PRAGMA database_list")}
            if not attached.get("main") or checked_path(attached["main"]) != source:
                return empty
            dataset = identity_from_connection(source_connection)["dataset_id"]
        else:
            wal, shm = Path(str(source)+"-wal"), Path(str(source)+"-shm")
            if wal.exists() and wal.stat().st_size and not shm.exists():
                return empty
            with closing(sqlite3.connect(source.as_uri()+"?mode=ro", uri=True, timeout=.15)) as native:
                native.execute("PRAGMA query_only=ON")
                dataset = identity_from_connection(native)["dataset_id"]
        if not os.path.samestat(info, source.stat()):
            return empty
        with closing(sqlite3.connect(checked_path(path).as_uri()+"?mode=ro", uri=True, timeout=.2)) as c:
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA query_only=ON")
            c.execute("BEGIN")
            cut = c.execute("""SELECT r.*,h.dataset,h.session,v.inspected
                FROM profile_result_cuts r JOIN closures h ON h.id=r.closure_id
                JOIN close_revisions v ON v.closure_id=r.closure_id AND v.revision=r.revision
                     AND v.manifest=r.manifest
                WHERE h.source_dev=? AND h.source_inode=? AND h.dataset=? AND h.rules=? AND r.rules=? AND r.published_at<=?
                  AND (? IS NULL OR h.session=?) AND (? IS NULL OR r.revision=?)
                  AND (? IS NULL OR r.manifest=?)
                ORDER BY h.session DESC,r.revision DESC,r.published_at DESC,r.id DESC LIMIT 1""",
                (info.st_dev, info.st_ino, dataset, CONSERVATIVE_RULES, RULES, cutoff,
                 session, session, revision, revision, manifest, manifest)).fetchone()
            if not cut:
                return empty
            relation, args = RELATION, [cut["closure_id"],cut["id"]]
            filters = filters or {}
            for field in ("engine","currency","family","symbol","market","settlement","origin"):
                if filters.get(field):
                    column = "r." if field in ("engine","origin") else "e."
                    relation += f" AND {column}{field}=? COLLATE NOCASE"
                    args.append(str(filters[field]))
            if filters.get("q"):
                relation += " AND e.symbol=? COLLATE NOCASE"
                args.append(str(filters["q"]).strip())
            summary = (json.loads(cut["summary"]) if relation == RELATION else _summary(c,relation,args))
            total = sum(item["n"] for item in summary if item["profile"]=="balanced")
            page = c.execute(f"""SELECT r.*,e.source_hash,e.symbol,e.family,e.currency,e.market,e.settlement,
                e.captured_at AS evidence_at,e.factual AS factual_result FROM {relation}
                ORDER BY (r.net_pnl IS NOT NULL) DESC,r.decision_at DESC,r.decision_key LIMIT ? OFFSET ?""",
                (*args, max(1,min(10,int(limit))), max(0,int(offset))))
            results = [dict(row) | {"entry_authority":False,"reconstructed":row["origin"]=="RECONSTRUCTED"}
                       for row in page]
            return empty | dict(state="HISTORICAL_OBSERVABLE",
                reason=("Comparación de señales al cierre de la rueda." if total else
                        "Sin señales con los tres perfiles verificables para esta selección."),
                session=cut["session"], as_of=cut["published_at"], manifest=cut["manifest"],
                revision=cut["revision"], dataset=cut["dataset"], release_sha=cut["release_sha"],
                parameters=json.loads(cut["parameters"]), parameter_hash=cut["parameter_hash"],
                inspected=cut["inspected"], total=total, comparable=cut["comparable"],
                excluded=json.loads(cut["excluded"]), native=cut["native"],
                reconstructed=cut["comparable"]-cut["native"], summary=summary, rows=results)
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError, KeyError):
        return empty | {"reason":"No se pudo verificar la publicación de resultados de la rueda."}
