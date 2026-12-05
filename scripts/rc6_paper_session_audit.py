"""Bounded financial projection of the installed spot PAPER ledger for one ART day."""

import re
import sqlite3
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from time import monotonic
from zoneinfo import ZoneInfo


def session_spot_execution_evidence(database, session, at):
    from bl_candle_engine import fingerprint
    from cd_spot_ledger import partition
    from rc6_trader_dashboard import paper_evidence as evidence
    from rc6_trader_dashboard.projection import Store, json_object

    def numeric(value):
        if value is None or isinstance(value, bool) or len(str(value)) > 90:
            return None
        try:
            n = Decimal(str(value))
            return str(n) if n.is_finite() else None
        except (ValueError, InvalidOperation):
            return None

    def identifier(value):
        return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./+-]{0,79}", value) else None

    def clock(value):
        stamp = evidence.clock(value)
        return stamp.astimezone(timezone.utc).isoformat() if stamp else None

    def numbers(item, fields):
        return {key: numeric(item.get(key)) for key in fields.split()}

    def clocks(item, fields):
        return {key: clock(item.get(key)) for key in fields.split()}

    def codes(item, fields):
        return {key: identifier(item.get(key)) for key in fields.split()}

    def position_id(value):
        if isinstance(value, str) and re.fullmatch(r"PAPER-[0-9a-fA-F]{32}", value):
            return value
        return None

    day = date.fromisoformat(session)
    art = ZoneInfo("America/Argentina/Buenos_Aires")
    start = datetime.combine(day, time.min, art)
    stop = min(start + timedelta(days=1), at.astimezone(art))
    if stop < start + timedelta(hours=17):
        raise ValueError("CLOSED_PAPER_SESSION_REQUIRED")
    bounds = (start.isoformat(), stop.isoformat())
    result = {"session": session, "from": bounds[0], "through_exclusive": bounds[1],
              "source": "PRODUCTION_PAPER", "states": {}, "positions": [], "buy_attempts": []}
    budget_end = monotonic() + 15
    with Store(database, now=at) as store:
        db = store.connection
        if db is None or db.execute("PRAGMA query_only").fetchone()[0] != 1:
            return {**result, "state": "NO_VERIFICADO", "reason": "QUERY_ONLY_UNAVAILABLE"}

        def guard(seconds=1.2):
            end = min(budget_end, monotonic() + seconds)
            db.set_progress_handler(lambda: int(monotonic() >= end), 600)

        def rows(scope, sql, args=(), cap=128):
            guard()
            try:
                records = db.execute(sql, args).fetchmany(cap + 1)
            except sqlite3.Error as exc:
                result["states"][scope] = getattr(exc, "sqlite_errorname", None) or "SQL_UNAVAILABLE"
                return []
            if len(records) > cap:
                result["states"][scope] = "ROW_LIMIT"
            return [dict(row) for row in records[:cap]]

        day_fills = rows("denominator", """SELECT COUNT(*) n,COUNT(DISTINCT f.paper_id) positions,
            COUNT(DISTINCT f.id) distinct_ids,SUM(CASE WHEN p.paper_id IS NULL OR p.source <> f.source THEN 1 ELSE 0 END) orphan
            FROM paper_fills f LEFT JOIN paper_positions p USING(paper_id) WHERE f.source='PRODUCTION_PAPER'
            AND julianday(f.filled_at)>=julianday(?) AND julianday(f.filled_at)<julianday(?)""", bounds)
        result["fill_denominator"] = day_fills[0] if day_fills else None
        pos = rows("positions", """SELECT p.* FROM paper_positions p WHERE p.source='PRODUCTION_PAPER'
            AND ((julianday(p.opened_at)<julianday(?) AND
                   (p.closed_at IS NULL OR julianday(p.closed_at)>=julianday(?))) OR p.paper_id IN
                (SELECT f.paper_id FROM paper_fills f WHERE f.source='PRODUCTION_PAPER'
                 AND julianday(f.filled_at)>=julianday(?) AND julianday(f.filled_at)<julianday(?)))
            ORDER BY p.opened_at,p.paper_id LIMIT 33""", (bounds[1], bounds[0], *bounds), 32)
        attempts = rows("buy_attempts", """SELECT d.id,d.decision_key,d.decided_at,d.symbol,d.strategy_version,d.score,
            json_extract(CASE WHEN json_valid(d.features_json) THEN d.features_json END,'$.reason_code') AS decision_code,
            g.id gate_id,g.evaluated_at,g.technical_gate,g.ai_gate,g.patrimonial_gate,g.final_result,g.reason,g.paper_id
            FROM paper_decisions d LEFT JOIN trade_gate_evaluations g USING(decision_key)
            WHERE d.source='PRODUCTION_PAPER' AND d.action='BUY'
            AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?)
            ORDER BY d.id LIMIT 257""", bounds, 256)
        for a in attempts:
            parts = (a.get("decision_key") or "").split(":")
            family_key = (parts[2] if len(parts)>5 else None)
            result["buy_attempts"].append({"id": a["id"], "gate_id": a["gate_id"], "paper_id": position_id(a["paper_id"]),
                **codes(a, "symbol strategy_version decision_code technical_gate ai_gate patrimonial_gate final_result"),
                "gate_reason": identifier(a["reason"]), "family": identifier(family_key),
                "engine": "SCALPING" if parts[0] == "SCALPING" else "NATIVE",
                **clocks(a, "decided_at evaluated_at"), **numbers(a,"score")})

        guard(2)
        fill_rows, learning, snapshots, triggers = evidence.financial_rows(store, pos)
        for p in pos:
            pid = p["paper_id"]
            if not position_id(pid):
                result["states"]["position_id"] = "UNSUPPORTED_PAPER_ID_FORMAT"
                continue
            identity = [identifier(p.get(k)) for k in evidence.FIELDS]
            if not all(identity):
                result["states"]["identity"] = "INCOMPLETE_FIVE_KEY"
            features = json_object(p.get("features_json"))
            sample = learning.get(pid, {})
            sample_key = sample.get("financial_admission_snapshot_key") or features.get("financial_admission_snapshot_key")
            receipt = snapshots.get(sample_key, {})
            validated = dict(p)
            evidence.financial_terms(validated, features, sample, receipt)
            evidence.deadlines(validated, features, at)
            pit = evidence.payload(receipt, sample_key) if validated.get("entry_authority") else {}
            raw_quote = pit.get("quote_used") or {}
            atom = pit.get("inputs_used") or {}
            policy = (features.get("exit_policy") or {}) if isinstance(features.get("exit_policy"), dict) else {}
            end = evidence.clock(p.get("closed_at"))
            closed_in_or_before = end is not None and end < stop
            info = {"paper_id": pid, "identity": identity, "opened_at": clock(p["opened_at"]),
                    "closed_at": clock(p.get("closed_at")) if closed_in_or_before else None,
                    "status_at_end": identifier(p["status"]) if closed_in_or_before else "OPEN",
                    **codes(p,"strategy_version currency_source"), **numbers(p,"quantity entry_price entry_cost stop_price target_price"),
                    "execution_style": identifier(features.get("execution_style")),
                    "strategy_id": identifier(features.get("strategy_id") or (features.get("performance_lineage") or {}).get("strategy_id")),
                    "admission_verified": bool(pit), **clocks(validated,"admission_at maxhold_at eod_at"),
                    "entry_quote": {**numbers(raw_quote,"bid ask bid_size ask_size last"), **clocks(raw_quote,"observed_at book_at trade_at"),
                                    **codes(raw_quote,"metadata_source last_kind")},
                    "signal": {**numbers(atom,"score momentum spread sma3 sma8 sma20"), **codes(atom,"reason_code")},
                    "expected_economics": {**numbers(validated.get("expected_economics") or {}, "net_reward_risk net_reward_per_unit net_loss_per_unit entry_cost stop_exit_cost target_exit_cost")},
                    "unit": validated.get("unit") if validated.get("unit") in {"acciones","certificados","participaciones","contratos","valor nominal"} else None,
                    "fills": []}
            if closed_in_or_before:
                info.update(**codes(p,"close_reason"), **numbers(p,"gross_pnl net_pnl exit_cost exit_price"))
            guard()
            try:
                before, _ = partition(db, p, start - timedelta(microseconds=1))
                after, _ = partition(db, p, stop - timedelta(microseconds=1))
                info.update(reconciled=True, quantity_start=numeric(before["quantity"]) if before else "0",
                            quantity_end=numeric(after["quantity"]) if after else "0")
            except (sqlite3.Error, ValueError, KeyError, TypeError, ArithmeticError):
                info["reconciled"] = False
                result["states"]["reconciliation"] = "POSITION_OR_SALES_UNRECONCILED"
            trigger = triggers.get(pid) or {}
            if trigger and clock(trigger.get("evaluated_at")) and evidence.clock(trigger["evaluated_at"]) < stop:
                info["trigger"] = {**codes(trigger,"cause market_source"), **clocks(trigger,"evaluated_at book_at received_at"),
                                   **numbers(trigger,"threshold_price bid bid_size")}
            intent = rows("exit_intents", """SELECT state,cause,due_at,supervised_at,attempts FROM paper_exit_intents
                         WHERE paper_id=? AND julianday(supervised_at)<julianday(?)""", (pid,bounds[1]))
            if intent:
                info["intent"] = {**codes(intent[0],"state cause"), **clocks(intent[0],"due_at supervised_at"),
                                  "attempts": intent[0]["attempts"]}
            fills = rows("fill_detail", """SELECT f.id,f.side,f.filled_at,f.quantity,f.price,f.costs,f.slippage,
                s.entry_cost assigned_entry_cost,s.gross_pnl,s.net_pnl,s.reason sale_reason,
                b.instrument_key,b.book_at,b.quantity book_quantity,b.side book_side,
                CASE WHEN length(b.book_json)<=4096 THEN b.book_json END AS book_json
                FROM paper_fills f LEFT JOIN paper_spot_sales s ON s.fill_id=f.id AND s.paper_id=f.paper_id
                LEFT JOIN paper_book_consumption b ON b.fill_id=f.id WHERE f.paper_id=?
                AND f.source='PRODUCTION_PAPER' AND julianday(f.filled_at)<julianday(?)
                ORDER BY f.id LIMIT 129""", (pid,bounds[1]),128)
            expected_book_key = fingerprint(dict(zip(("symbol","family","market","currency","settlement"), identity)))
            for f in fills:
                when = evidence.clock(f["filled_at"])
                body = json_object(f["book_json"])
                valid_book = (all(identity) and f["instrument_key"] == expected_book_key and f["book_side"] == f["side"]
                              and numeric(f["quantity"]) is not None and evidence.number(f["quantity"]) == evidence.number(f["book_quantity"])
                              and bool(when and evidence.clock(f["book_at"]) and evidence.clock(f["book_at"]) <= when))
                fill = {"id": f["id"], "side": identifier(f["side"]), "filled_at": clock(f["filled_at"]),
                        "in_session": bool(when and start <= when < stop),
                        **numbers(f,"quantity price costs slippage assigned_entry_cost gross_pnl net_pnl"),
                        "sale_reason": identifier(f.get("sale_reason")), "book_link_verified": bool(valid_book)}
                if valid_book:
                    fill["consumed_book"] = {"book_at": clock(f["book_at"]), **numbers(body,"bid ask bid_size ask_size")}
                info["fills"].append(fill)
            linked_fills = fill_rows.get(pid, [])
            side = evidence.entry_side(p, linked_fills)
            age_budget = evidence.number(policy.get("book_max_age_seconds", 120))
            max_age = float(age_budget) if age_budget and 0 < age_budget <= 86400 else 120
            trajectory = evidence.book_window(store, p, side, end if closed_in_or_before else stop, max_age,
                                              min(budget_end, monotonic()+0.9))
            info["mfe_pct"] = numeric(trajectory.get("mfe"))
            info["mae_pct"] = numeric(trajectory.get("mae"))
            info["book_coverage"] = trajectory.get("trajectory_coverage")
            info["trajectory_reason"] = trajectory.get("trajectory_reason")
            result["positions"].append(info)
        if store.errors:
            result["states"]["dashboard_financial_projection"] = dict(Counter(store.errors))
        included = [f["id"] for p in result["positions"] for f in p["fills"] if f["in_session"]]
        result["distinct_session_fill_ids"] = len(set(included))
        result["coverage_matches"] = bool(day_fills and day_fills[0]["n"] == len(included) == len(set(included))
                                          and not day_fills[0]["orphan"] and not result["states"])
        result["state"] = "OBSERVED" if result["coverage_matches"] else "NO_VERIFICADO"
    return result
