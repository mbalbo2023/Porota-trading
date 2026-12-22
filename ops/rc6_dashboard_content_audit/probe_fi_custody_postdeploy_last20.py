"""Bounded physical postdeploy FI/PAPER/FCI/Telegram and resource audit.
No new scheduler, writer, network provider request or raw holding export.
Optional bounded 20-session historical census does not certify full PnL.
Uses exact independently supplied Deploy V2 artifact receipt and owner state.
"""
from datetime import datetime,timezone,timedelta
from pathlib import Path
import argparse,json,re,hashlib
ROOT=Path("/opt/porota-trading")
OBSERVER = '# Query-only exact identity/safety check and bounded outbox projection.\nimport os,sys,json,sqlite3,time,re\nfrom datetime import datetime,timezone\nfrom cg_paper_workspace import database_path\nassert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"\nassert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==tuple(sys.argv[1:3])\nnow=datetime.now(timezone.utc)\nout={"source_sha":sys.argv[1],"source_tree":sys.argv[2],"phase":sys.argv[4],"query_only":True,\n     "cut_at_utc":now.isoformat(),"real_orders_sent":0,"sqlite_version":sqlite3.sqlite_version}\ndef safe(db,q,args=()):\n    started=time.monotonic()\n    db.set_progress_handler(lambda:int(time.monotonic()-started>.25),500)\n    try:\n        rows=db.execute(q,args).fetchall()\n        return {"state":"OBSERVED","elapsed_ms":round((time.monotonic()-started)*1000,3),"rows":rows}\n    except sqlite3.Error as e:\n        return {"state":"NO_VERIFICADO","sqlite":getattr(e,"sqlite_errorname",None)}\n    finally: db.set_progress_handler(None,0)\nwith sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.15) as db:\n    db.execute("PRAGMA query_only=ON");db.execute("BEGIN")\n    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n    out["telegram"]={}\n    for state in ("PENDING","SENDING","SENT","DEAD"):\n        out["telegram"][state]=safe(db,"SELECT count(*), min(created_at), max(attempts) FROM (SELECT created_at,attempts FROM paper_notification_outbox WHERE state=? LIMIT 1001)",(state,))\n    out["telegram"]["worker"]=safe(db,"SELECT heartbeat_at,CASE WHEN state IN (\'RUNNING\',\'NOT_CONFIGURED\',\'SUPPRESSED_ROUTINE\',\'RETRY\',\'SENT\',\'DEAD\',\'ERROR\') THEN state ELSE \'OTHER\' END,cooldown_until FROM paper_notification_worker WHERE id=1")\n    out["telegram"]["ack_delay_recent"]=safe(db,"SELECT count(*),round(avg((julianday(sent_at)-julianday(created_at))*86400),3),round(max((julianday(sent_at)-julianday(created_at))*86400),3) FROM (SELECT created_at,sent_at FROM paper_notification_outbox WHERE state=\'SENT\' ORDER BY id DESC LIMIT 128)")\n    out["telegram"]["claim_plan"]=safe(db,"EXPLAIN QUERY PLAN SELECT id FROM paper_notification_outbox WHERE state=\'PENDING\' AND julianday(next_attempt_at)<=julianday(?) ORDER BY priority,id LIMIT 1",(now.isoformat(),))\n    out["telegram"]["scope"]="COUNTS_CAPPED_1001_UNORDERED_SUBSET_MIN_MAX_NOT_FULL_HISTORY;_ACK_LAST_128_SENT"\n    assert db.total_changes==0 and db.in_transaction and db.execute("PRAGMA query_only").fetchone()==(1,)\n    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n# Exact installed native check; output codes/timestamps only, no receipt contents.\nfrom rc6_paper_admission_gate import (paper_admission_check, _iol_t10_state, _read_gate, RUNTIME_V2_RECEIPT, TZ)\nfrom co_market_sessions_hf6 import byma_paper_spot_phase\nat=datetime.now(TZ)\nc=paper_admission_check(now=at)\nout[\'admission\']={\'phase\':byma_paper_spot_phase(at),\'allowed\':c.allowed,\'reason\':c.reason,\n                  \'source\':c.source,\'receipt_at\':c.receipt_at.isoformat() if c.receipt_at else None,\n                  \'t10_state\':c.t10_state,\'checked_at\':at.isoformat()}\ntry:\n    state,_,issued=_iol_t10_state(RUNTIME_V2_RECEIPT,lambda p:_read_gate(p,root_owned=True),\n                                 now=at,candidate=os.environ[\'POROTA_BUILD_SHA\'])\n    out[\'t10\']={\'state\':state,\'receipt_at\':issued.isoformat() if issued else None}\nexcept (OSError,ValueError,TypeError,KeyError) as e:\n    reason=str(e)\n    out[\'t10\']={\'state\':\'NO_VERIFICADO\',\'reason\':reason if re.fullmatch(r\'[A-Z0-9_]{1,100}\',reason) else type(e).__name__}\n"""Bounded, read-only postdeploy FI administrative cancellation verification.\n\nPass the independently downloaded physical Deploy V2 receipt and pinned release,\ntarget, plan and approval values. Never print the supplied receipt or DB rows.\nThis fragment reads installed code in the physical candidate and opens only a\nmode=ro/query_only snapshot. No broker constructor, network or writer.\n"""\n\n\ndef bounded_fi_admin_postdeploy(path, deploy_receipt, *, expected_source_sha,\n                                expected_source_tree, expected_target_sha256,\n                                expected_plan_sha256, expected_approval_comment_id):\n    import hashlib\n    import json\n    import re\n    import sqlite3\n    import time\n    from collections import Counter\n    from contextlib import closing\n    from datetime import timedelta\n    from pathlib import Path\n    from decimal import Decimal\n\n    started = time.monotonic()\n    deadline = started + 3.0\n    vm = 0\n    CAP = 128\n    EVENT_CAP = 512\n\n    def expired():\n        return time.monotonic() >= deadline or vm >= 400000\n\n    def progress():\n        nonlocal vm\n        vm += 1000\n        return int(expired())\n\n    def need(ok, reason):\n        if not ok:\n            raise ValueError(reason)\n\n    def digest(v):\n        return hashlib.sha256(json.dumps(v, sort_keys=True, separators=(",", ":"),\n                                         allow_nan=False).encode()).hexdigest()\n\n    result = {"state": "NO_VERIFICADO", "scope": "EXACT_NATIVE_ON_ADMIN_CANCEL_PIT_AND_CASH_COMPONENT",\n              "read_only": True, "host_mutations": 0, "provider_requests": 0,\n              "budget_seconds": 3, "max_vm_steps": 400000, "target_state": "NO_VERIFICADO",\n              "aggregate_cash_reconciliation": "NO_VERIFICADO_NOT_RECOMPUTED"}\n\n    # These are the only error details returned; no underlying error text,\n    # identifiers, amounts, NAVs, contract objects or receipt bodies.\n    reason = "DEPLOY_RECEIPT_UNVERIFIED"\n    try:\n        need(all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{40}", v)\n                 for v in (expected_source_sha, expected_source_tree)) and\n             all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v)\n                 for v in (expected_target_sha256, expected_plan_sha256)) and\n             isinstance(expected_approval_comment_id, str) and\n             re.fullmatch(r"[1-9][0-9]*", expected_approval_comment_id), reason)\n        r = deploy_receipt\n        need(isinstance(r, dict) and r.get("schema") == "porota.rootless.deploy.v1" and\n             r.get("state") == "VALIDADO_RUNTIME" and r.get("phase") == "COMPLETE" and\n             r.get("source_sha") == expected_source_sha and\n             r.get("source_tree") == expected_source_tree and\n             r.get("operating_mode") == "PRODUCTION_PAPER" and r.get("execution_mode") == "SIMULATION"\n             and type(r.get("real_orders_sent")) is int and r["real_orders_sent"] == 0 and\n             r.get("ppi_watch_touched") is False and r.get("boca_touched") is False, reason)\n        proof = r.get("fi_admin_cancellation")\n        need(isinstance(proof, dict) and proof.get("target_sha256") == expected_target_sha256\n             and proof.get("plan_sha256") == expected_plan_sha256\n             and proof.get("approval_comment_id") == expected_approval_comment_id\n             and proof.get("policy") == "POROTA_FI_ADMIN_CANCEL_V1"\n             and proof.get("state") == "CANCELLED_ADMIN" and type(proof.get("count")) is int\n             and proof["count"] == 1 and type(proof.get("real_orders_sent")) is int\n             and proof["real_orders_sent"] == 0 and proof.get("market_sale_created") is False\n             and proof.get("real_routes_used") == [] and proof.get("writer_reserved_through_retire") is True\n             and proof.get("fund_prefixes_unchanged_at_commit") is True\n             and proof.get("verified_after_start") is True\n             and all(isinstance(proof.get(k), str) and re.fullmatch(pattern, proof[k])\n                     for k,pattern in (("receipt_sha256",r"[0-9a-f]{64}"),\n                                       ("predecessor_source_sha",r"[0-9a-f]{40}"),\n                                       ("predecessor_source_tree",r"[0-9a-f]{40}"),\n                                       ("predecessor_attempt",r"[1-9][0-9]*-[1-9][0-9]*")))\n             and proof["predecessor_source_sha"] != expected_source_sha\n             and proof["predecessor_source_tree"] != expected_source_tree, reason)\n        continuity = r.get("paper_exit_continuity")\n        need(isinstance(continuity, dict) and continuity.get("writer_reserved_through_retire") is True, reason)\n        result.update(source_sha=expected_source_sha, source_tree=expected_source_tree,\n                      target_sha256=expected_target_sha256, plan_sha256=expected_plan_sha256,\n                      receipt_sha256=proof["receipt_sha256"], deploy_receipt_bound=True)\n        reason = "INSTALLED_VALIDATOR_UNAVAILABLE"\n        from bs_instrument_contracts import aware_datetime\n        from cd_spot_ledger import partition, entry_terms\n        from rc6_fixed_income_event_ledger import snapshot_at\n        from rc6_fixed_income_portfolio_bridge import position_at\n        from rc6_fixed_income_admin_cancel import validate_cancellation, TABLE\n\n        # Verify module uses installed candidate, not code from predeploy probe.\n        reason = "READ_ONLY_DATABASE_UNAVAILABLE"\n        with closing(sqlite3.connect(Path(path).as_uri()+"?mode=ro", uri=True, timeout=.15)) as db:\n            db.row_factory = sqlite3.Row\n            db.execute("PRAGMA query_only=ON")\n            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 524288)\n            db.set_progress_handler(progress,1000)\n            db.execute("BEGIN")\n\n            def safety():\n                row = db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()\n                return row and tuple(row) == ("PRODUCTION_PAPER", 0) and type(row[1]) is int\n\n            reason = "PAPER_ZERO_UNVERIFIED"\n            need(safety(), reason)\n            reason = "EXACT_TARGET_UNVERIFIED"\n            ids = db.execute("SELECT paper_id FROM " + TABLE + " LIMIT ?", (CAP+1,)).fetchall()\n            need(0 < len(ids) <= CAP, reason)\n            selected = [x[0] for x in ids if isinstance(x[0], str)\n                        and hashlib.sha256(x[0].encode()).hexdigest() == expected_target_sha256]\n            need(len(selected) == 1, reason)\n            pid = selected[0]\n            # Bound potentially malformed fill cardinality before installed validator\n            # can fetch all rows for this target.\n            need(len(db.execute("SELECT 1 FROM paper_fills WHERE paper_id=? LIMIT 2", (pid,)).fetchall()) == 1,\n                 "ORIGINAL_BUY_CARDINALITY")\n            reason = "PHYSICAL_RECEIPT_MISMATCH"\n            checked = validate_cancellation(db, pid)\n            expected_authority = {"candidate_sha": expected_source_sha, "candidate_tree": expected_source_tree,\n                                  "predecessor_sha": proof["predecessor_source_sha"],\n                                  "predecessor_tree": proof["predecessor_source_tree"],\n                                  "predecessor_attempt": proof["predecessor_attempt"],\n                                  "approval_comment_id": expected_approval_comment_id,\n                                  "paper_id": pid, "plan_sha256": expected_plan_sha256}\n            need(checked["receipt_sha256"] == proof["receipt_sha256"]\n                 and checked["plan_sha256"] == expected_plan_sha256\n                 and checked["authority"] == expected_authority\n                 and checked["state"] == "CANCELLED_ADMIN"\n                 and aware_datetime(checked["cancelled_at"]) == aware_datetime(proof["cancelled_at"])\n                 and checked["real_orders_sent"] == 0 and checked["sell_simulated_created"] is False, reason)\n            root = db.execute("SELECT * FROM paper_positions WHERE paper_id=?", (pid,)).fetchone()\n            at = aware_datetime(checked["cancelled_at"])\n            before = at-timedelta(microseconds=1)\n            reason = "PIT_BOUNDARY_MISMATCH"\n            need(aware_datetime(root["opened_at"]) <= before, reason)\n            prior, prior_realized = partition(db, root, before)\n            current, current_realized = partition(db, root, at)\n            fi_before, fi_at = position_at(db,pid,before), position_at(db,pid,at)\n            seed_before, seed_at = snapshot_at(db,pid,before), snapshot_at(db,pid,at)\n            need(prior and prior["status"] == "OPEN" and not prior_realized and\n                 current is None and not current_realized and fi_before is not None and fi_at is None\n                 and seed_before is not None and seed_at is None, reason)\n            need(prior["paper_id"] == pid and current is None and\n                 fi_before.family == "OBLIGACIONES" and fi_before.event_count == 0 and\n                 not fi_before.cash_by_currency and not fi_before.coupon_by_currency and\n                 not fi_before.principal_by_currency and not seed_before.cash_by_currency\n                 and fi_before.redeemed_nominal == 0, reason)\n            reason = "TARGET_CASH_COMPONENT_MISMATCH"\n            qty, entry_fee, price, factor = entry_terms(prior)\n            buy = db.execute("SELECT * FROM paper_fills WHERE paper_id=?", (pid,)).fetchone()\n            seed = db.execute("SELECT seed_sha256 FROM paper_fi_lots WHERE paper_id=?", (pid,)).fetchone()\n            need(dict(buy) == checked["plan"]["buy"] and buy["side"] == "BUY_SIMULATED"\n                 and seed[0] == checked["plan"]["seed_sha256"] and qty == fi_before.initial_nominal\n                 == fi_before.residual_nominal == seed_before.initial_nominal == seed_before.residual_nominal\n                 and Decimal(buy["quantity"]) == qty and Decimal(buy["price"]) == price\n                 and Decimal(buy["costs"]) == entry_fee, reason)\n            # Exact target\'s contribution to broker._reconciled_balance:\n            # committed_pre = entry_price*quantity*multiplier + historical fee.\n            # No native sale, cash event, receivable, or realized root contribution.\n            # At cancellation target is neither an opened nor a closed realization\n            # and the native cash/receivable journals are empty. Other assets may\n            # move simultaneously; do not claim whole-book cash delta or export amount.\n            original_reserve = price*qty*factor+entry_fee\n            committed_before = price*qty*factor+entry_fee if prior else Decimal(0)\n            committed_after = price*qty*factor+entry_fee if current else Decimal(0)\n            need(original_reserve > 0 and committed_before-committed_after == original_reserve\n                 and committed_after == 0, reason)\n            relations = {"economic_events":"paper_fi_economic_events", "cash_entries":"paper_fi_cash_entries",\n                         "native_sales":"paper_fi_native_sales", "spot_sales":"paper_spot_sales",\n                         "sale_receivables":"paper_sale_receivables"}\n            for tbl in relations.values():\n                need(db.execute("SELECT 1 FROM "+tbl+" WHERE paper_id=? LIMIT 1",(pid,)).fetchone() is None, reason)\n            for tbl in ("paper_fi_native_maturities",):\n                if db.execute("SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=?",(tbl,)).fetchone():\n                    need(db.execute("SELECT 1 FROM "+tbl+" WHERE paper_id=? LIMIT 1",(pid,)).fetchone() is None, reason)\n            sample = db.execute("SELECT label_timestamp,net_return_pct,outcome,duration_minutes FROM paper_learning_samples WHERE paper_id=?",(pid,)).fetchone()\n            need(sample is None or all(x is None for x in sample), reason)\n            need(all(root[k] is None for k in ("exit_price","exit_cost","gross_pnl","net_pnl")), reason)\n            result.update(target_state="VALIDADO_RUNTIME", pit_before_open=True, pit_at_cancel_absent=True,\n                          original_seed_buy_unchanged=True, original_cause_preserved=True,\n                          original_reservation_released_once=True, reservation_proof="TARGET_COMMITTED_CASH_COMPONENT_ONLY",\n                          sell_fills=0, economic_cash_events=0, sale_receivables=0, realized_outcomes=0,\n                          labels=0, real_orders_sent=0)\n\n            # Deploy receipt carries the verified prefix digest. Independently\n            # reproduce the exact digest from the physical FCI journal prefixes\n            # visible at the ON commit, allowing later legitimate append-only\n            # events. No lifecycle ID or amount is exported. This is not proof\n            # that a NAV or a subsequent FCI trade is economically correct.\n            reason = "FCI_DEPLOY_PREFIX_EVIDENCE_UNVERIFIED"\n            counts_keys = ("pending_native_fund_subscriptions","pending_native_fund_redemptions",\n                           "settled_native_fund_holdings")\n            need(all(type(continuity.get(k)) is int and continuity[k]>=0 for k in counts_keys), reason)\n            n = sum(continuity[k] for k in counts_keys)\n            expected = continuity.get("native_ledger_sha256")\n            if n:\n                need(continuity.get("fund_handoff_policy") == "RC6_NATIVE_PAPER_JOURNAL_V1" and\n                     continuity.get("predecessor_attempt") == expected_authority["predecessor_attempt"] and\n                     continuity.get("predecessor_source_sha") == expected_authority["predecessor_sha"] and\n                     continuity.get("native_prefixes_verified_after_start") is True and\n                     isinstance(expected,str) and re.fullmatch(r"[0-9a-f]{64}",expected) and\n                     type(continuity.get("native_events")) is int and continuity["native_events"] >= n, reason)\n            else:\n                need(continuity.get("paper_book_flat") is True and expected is None, reason)\n            result["fci"] = {"deploy_prefix_receipt_verified": True, "active_at_commit": n,\n                             "native_events_at_commit": continuity.get("native_events",0),\n                             "counts_at_commit": {k:continuity[k] for k in counts_keys},\n                             "independent_prefix_state": "NO_VERIFICADO"}\n            reason = "FCI_PHYSICAL_PREFIX_CAP_OR_MISMATCH"\n            lives = db.execute("SELECT lifecycle_id,state FROM paper_family_lifecycle WHERE family=\'FCI\' ORDER BY lifecycle_id LIMIT ?",(CAP+1,)).fetchall()\n            need(len(lives)<=CAP, reason)\n            prefixes=[]; at_commit=Counter(); now_active=0; all_events=0\n            for key,current_state in lives:\n                need(not expired() and all_events<=EVENT_CAP,reason)\n                events=[dict(e) for e in db.execute(\n                    "SELECT * FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid LIMIT ?",\n                    (key,EVENT_CAP-all_events+1))]\n                need(0<len(events)<=EVENT_CAP-all_events and all(e["family"]=="FCI" for e in events),reason)\n                all_events+=len(events)\n                clocks=[aware_datetime(e["occurred_at"]) for e in events]\n                need(clocks==sorted(clocks) and current_state==events[-1]["to_state"],reason)\n                prefix=[e for e,t in zip(events,clocks) if t<=at]\n                if prefix and prefix[-1]["to_state"]!="REDEEMED":\n                    at_commit[prefix[-1]["to_state"]]+=1\n                    prefixes.append((key,len(prefix),digest(prefix)))\n                now_active+=int(current_state!="REDEEMED")\n            need(sum(at_commit.values())==n and\n                 at_commit["SUBSCRIBE_REQUESTED"]==continuity[counts_keys[0]] and\n                 at_commit["REDEEM_REQUESTED"]==continuity[counts_keys[1]] and\n                 at_commit["SETTLED"]+at_commit["NAV_MARKED"]==continuity[counts_keys[2]],reason)\n            need((n and digest(prefixes)==expected and sum(p[1] for p in prefixes)==continuity["native_events"])\n                 or (not n and not prefixes),reason)\n            result["fci"].update(independent_prefix_state="VALIDADO_RUNTIME",\n                                 active_now=now_active,\n                                 native_ledger_sha256=expected)\n            reason = "READ_ONLY_POSTCHECK_OR_BUDGET"\n            need(not expired() and db.total_changes==0 and db.in_transaction and\n                 db.execute("PRAGMA query_only").fetchone()[0]==1 and safety(),reason)\n            result["state"]="VALIDADO_RUNTIME"\n    except (ValueError, TypeError, KeyError, AttributeError, ImportError, ArithmeticError,\n            IndexError, OSError, sqlite3.Error):\n        result["reason"] = "READ_BUDGET_EXPIRED" if expired() else reason\n        result["state"] = "NO_VERIFICADO"\n    finally:\n        result["elapsed_ms"] = round((time.monotonic()-started)*1000,3)\n        result["vm_steps_upper_approx"] = vm\n    return result\n\n"""Postdeploy READ_ONLY dashboard-source verification; no identities or amounts emitted."""\ndef bounded_fi_admin_dashboard_sql(path, cut, *, target_sha256, source_sha, source_tree):\n    from collections import Counter\n    from contextlib import closing\n    from datetime import datetime, timedelta, timezone\n    from decimal import Decimal, DecimalException\n    from zoneinfo import ZoneInfo\n    from bs_instrument_contracts import register_exact_time_sql\n    from rc6_paper_family_lifecycle import fund_admission_position_count\n    import hashlib, json, re, sqlite3, time\n\n    ART=ZoneInfo("America/Argentina/Buenos_Aires")\n    CURRENCIES=("ARS","USD","USD_CCL","USD_MEP")\n    FCI_STATES={"SUBSCRIBE_REQUESTED","PENDING","NAV_APPLIED","SETTLED","NAV_MARKED","REDEEM_REQUESTED","REDEEMED","SUBSCRIBE"}\n    HEALTH={"CURRENT","STALE_MARKS"}\n    max_rows=256\n    deadline=time.monotonic()+3.5\n    vm=0\n    def progress():\n        nonlocal vm\n        vm+=1000\n        return int(vm>=300000 or time.monotonic()>=deadline)\n    def expired():\n        return vm>=300000 or time.monotonic()>=deadline\n    def stamp(raw):\n        t=datetime.fromisoformat(raw) if isinstance(raw,str) else raw\n        if not isinstance(t,datetime) or t.utcoffset() is None:raise ValueError("CLOCK")\n        return t.astimezone(timezone.utc)\n    def amount(raw):\n        if not isinstance(raw,str) or not 0<len(raw)<=100:raise ValueError("AMOUNT")\n        a=Decimal(raw)\n        if not a.is_finite() or a.adjusted()>24 or a.as_tuple().exponent < -18:raise ValueError("AMOUNT")\n        return a\n    def safe_enum(raw,allowed):\n        return raw if isinstance(raw,str) and raw in allowed else "NO_VERIFICADO"\n\n    out={"state":"NO_VERIFICADO","scope":"SAME_CUT_DASHBOARD_ADMIN_VOID_EXCLUSION_AND_CURRENCY_SNAPSHOTS",\n         "host_mutations":0,"provider_requests":0,"read_only":True,"row_cap":max_rows}\n    if not all(isinstance(x,str) and re.fullmatch(pattern,x) for x,pattern in (\n                  (target_sha256,r"[0-9a-f]{64}"),(source_sha,r"[0-9a-f]{40}"),(source_tree,r"[0-9a-f]{40}"))):\n        return dict(out,reason="EXACT_RELEASE_TARGET_REQUIRED")\n    cut=stamp(cut)\n    out["cut_at"]=cut.isoformat()\n    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.15)) as db:\n        db.row_factory=sqlite3.Row\n        db.execute("PRAGMA query_only=ON")\n        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,131072)\n        register_exact_time_sql(db)\n        db.set_progress_handler(progress,1000)\n        try:\n            db.execute("BEGIN")\n            def safe_state():\n                r=db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()\n                return r is not None and tuple(r)==("PRODUCTION_PAPER",0) and type(r[1]) is int\n            if not safe_state():return dict(out,reason="PAPER_ZERO_UNVERIFIED")\n            # Rootless action already validates the receipt itself; only resolve\n            # exact release/target here. Never dump receipt/authority bytes.\n            found=db.execute("""SELECT paper_id FROM paper_fi_admin_cancellations\n                ORDER BY rowid DESC LIMIT 33""").fetchall()\n            if len(found)>32:return dict(out,reason="FI_ADMIN_RECEIPT_TAIL_BOUND")\n            ids=[r[0] for r in found if isinstance(r[0],str) and len(r[0])<=128 and\n                 hashlib.sha256(r[0].encode()).hexdigest()==target_sha256]\n            if len(ids)!=1:return dict(out,reason="FI_ADMIN_TARGET_UNVERIFIED")\n            pid=ids[0]\n            rec=db.execute("""SELECT CASE WHEN length(CAST(receipt_json AS BLOB))<=65536 THEN receipt_json END\n                FROM paper_fi_admin_cancellations WHERE paper_id=? LIMIT 2""",(pid,)).fetchall()\n            if len(rec)!=1 or not isinstance(rec[0][0],str):return dict(out,reason="FI_ADMIN_RECEIPT_UNVERIFIED")\n            receipt=json.loads(rec[0][0]); auth=receipt["authority"]\n            if (receipt.get("paper_id")!=pid or receipt.get("state")!="CANCELLED_ADMIN"\n                    or auth.get("candidate_sha")!=source_sha or auth.get("candidate_tree")!=source_tree):\n                return dict(out,reason="FI_ADMIN_RECEIPT_RELEASE_MISMATCH")\n            cancelled=stamp(receipt["cancelled_at"])\n            if cancelled>cut:return dict(out,reason="FI_ADMIN_CANCEL_CLOCK_UNVERIFIED")\n            admin=db.execute("""SELECT source,asset_class,status,closed_at,currency,exit_price,exit_cost,gross_pnl,net_pnl\n                FROM paper_positions WHERE paper_id=? LIMIT 2""",(pid,)).fetchall()\n            if (len(admin)!=1 or admin[0]["source"]!="PRODUCTION_PAPER" or admin[0]["asset_class"]!="OBLIGACIONES"\n                    or admin[0]["status"]!="CANCELLED_ADMIN" or stamp(admin[0]["closed_at"])!=cancelled\n                    or admin[0]["currency"] not in CURRENCIES\n                    or any(admin[0][k] is not None for k in ("exit_price","exit_cost","gross_pnl","net_pnl"))):\n                return dict(out,reason="FI_ADMIN_POSITION_PROJECTION_UNVERIFIED")\n            out.update(target_sha256=target_sha256,paper_zero_verified=True,release_match=True,admin_day=cancelled.astimezone(ART).date().isoformat())\n            # Same source/status rules as /analitica and /analitica/salidas.\n            # Exact calendar cut avoids treating an administrative closed_at as a market exit.\n            day=cancelled.astimezone(ART).date()\n            low=datetime.combine(day,datetime.min.time(),ART)\n            end=low+timedelta(days=1)\n            day_rows=db.execute("""SELECT paper_id,asset_class,currency,closed_at,net_pnl,gross_pnl,entry_cost,exit_cost\n                FROM paper_positions WHERE source=\'PRODUCTION_PAPER\' AND status=\'CLOSED\'\n                AND julianday(closed_at)>=julianday(?) AND julianday(closed_at)<julianday(?)\n                ORDER BY closed_at DESC LIMIT 257""",(low.isoformat(),end.isoformat())).fetchall()\n            counts={}; clean=True\n            if len(day_rows)>max_rows:\n                out["closed_trades"]={"state":"NO_VERIFICADO","reason":"DAILY_CLOSE_CAP"}\n            else:\n                by_unit={}; on_unit={}; exclude=True\n                for row in day_rows:\n                    if not low<=stamp(row["closed_at"])<end or stamp(row["closed_at"])>cut or row["currency"] not in CURRENCIES:\n                        clean=False;continue\n                    exclude=exclude and row["paper_id"]!=pid\n                    currency=row["currency"]\n                    for scoped in (by_unit,on_unit) if row["asset_class"]=="OBLIGACIONES" else (by_unit,):\n                        c=scoped.setdefault(currency,Counter())\n                        c["market_closes"]+=1\n                        try:\n                            net,gross,entry,exit_=(amount(row[k]) for k in ("net_pnl","gross_pnl","entry_cost","exit_cost"))\n                            c["wins"]+=int(net>0);c["losses"]+=int(net<0);c["ties"]+=int(net==0)\n                            # Identical gross, fee, net invariant to ledger (no values emitted).\n                            c["pnl_fee_mismatches"]+=int(gross-entry-exit_!=net)\n                        except (ValueError,DecimalException):\n                            c["invalid_amounts"]+=1\n                out["closed_trades"]={"state":"OBSERVED" if clean and exclude else "NO_VERIFICADO",\n                   "target_excluded":exclude,"scope":"ART_CANCEL_DAY_CLOSED_TRADE_ROWS",\n                   "all_by_currency":{k:dict(v) for k,v in sorted(by_unit.items())},\n                   "on_by_currency":{k:dict(v) for k,v in sorted(on_unit.items())}}\n            r=db.execute("""SELECT 1 FROM paper_positions WHERE paper_id=? AND source=\'PRODUCTION_PAPER\'\n              AND status=\'CLOSED\' LIMIT 1""",(pid,)).fetchone()\n            receipts={table:len(db.execute("SELECT 1 FROM "+table+" WHERE paper_id=? LIMIT 2",(pid,)).fetchall())\n                     for table in ("paper_sale_receivables","paper_spot_sales","paper_fi_native_sales")}\n            out["market_receipt_exclusion"]={"state":"OBSERVED","target_is_closed_trade":r is not None,\n                 "target_receipt_counts":receipts,"target_absent_from_receipt_sources":all(v==0 for v in receipts.values())}\n            # /riesgo\'s exact latest snapshots, same-id reconciliation receipt,\n            # quality clock and no currency mixing. Compare ledger algebra privately.\n            equity={}\n            components=("cash","exposure","pending_proceeds","caucion_principal","caucion_accrued")\n            for currency in CURRENCIES:\n                row=db.execute("""SELECT id,measured_at,currency,cash,exposure,pending_proceeds,caucion_principal,\n                    caucion_accrued,equity FROM paper_equity_by_currency WHERE currency=? ORDER BY id DESC LIMIT 1""",(currency,)).fetchone()\n                rr=db.execute("SELECT equity_id,futures_unrealized_pnl FROM paper_equity_reconciliation WHERE currency=?",(currency,)).fetchone()\n                qr=db.execute("SELECT measured_at,state,stale_positions FROM paper_valuation_quality WHERE currency=?",(currency,)).fetchone()\n                v={"state":"NO_VERIFICADO","quality_state":"NO_VERIFICADO","past_admin_cut":False,"same_reconciliation_id":False,"same_quality_cut":False,"arithmetic_reconciled":False}\n                if row is not None:\n                    at=stamp(row["measured_at"]);v.update(measured_at=at.isoformat(),past_admin_cut=cancelled<=at<=cut,\n                       same_reconciliation_id=rr is not None and rr["equity_id"]==row["id"],\n                       same_quality_cut=qr is not None and stamp(qr["measured_at"])==at)\n                    if v["same_quality_cut"]:\n                        v.update(quality_state=safe_enum(qr["state"],HEALTH),\n                           stale_positions=qr["stale_positions"] if type(qr["stale_positions"]) is int and qr["stale_positions"]>=0 else "NO_VERIFICADO")\n                    if v["same_reconciliation_id"]:\n                        try:\n                            v["arithmetic_reconciled"]=sum((amount(row[k]) for k in components),Decimal(0))+amount(rr["futures_unrealized_pnl"])==amount(row["equity"])\n                        except (ValueError,DecimalException):pass\n                    if (v["past_admin_cut"] and v["same_reconciliation_id"] and v["same_quality_cut"]\n                            and v["arithmetic_reconciled"] and v["quality_state"]!="NO_VERIFICADO"):\n                        v["state"]="OBSERVED"\n                equity[currency]=v\n            out["currency_snapshots"]=equity\n            # FCI parent status vs independent event-based active count; not\n            # an admin closure route. No amounts, symbols or lifecycle IDs.\n            funds=db.execute("""SELECT lifecycle_id,state,updated_at FROM paper_family_lifecycle\n                WHERE family=\'FCI\' AND state!=\'REDEEMED\' ORDER BY rowid LIMIT 33""").fetchall()\n            if len(funds)>32:\n                out["fci"]={"state":"NO_VERIFICADO","reason":"FCI_ACTIVE_CAP"}\n            elif any(stamp(r["updated_at"])>cut or r["state"] not in FCI_STATES for r in funds):\n                out["fci"]={"state":"NO_VERIFICADO","reason":"FCI_PARENT_CLOCK_OR_STATE"}\n            else:\n                active=fund_admission_position_count(cut,connection=db)\n                event_states=Counter();bounded=True\n                for f in funds:\n                    events=db.execute("""SELECT to_state,occurred_at FROM paper_family_lifecycle_events\n                        WHERE family=\'FCI\' AND lifecycle_id=? ORDER BY rowid LIMIT 257""",(f["lifecycle_id"],)).fetchall()\n                    if len(events)>max_rows or not events or any(stamp(e["occurred_at"])>cut for e in events):\n                        bounded=False;break\n                    event_states.update(safe_enum(e["to_state"],FCI_STATES) for e in events)\n                out["fci"]={"state":"OBSERVED" if bounded and active==len(funds) and "NO_VERIFICADO" not in event_states else "NO_VERIFICADO",\n                    "active_parent_count":len(funds),"active_event_count":active,\n                    "parent_states":dict(Counter(f["state"] for f in funds)),\n                    "active_parent_event_states":dict(event_states)}\n            if expired() or db.total_changes or not safe_state():\n                return {**out,"state":"NO_VERIFICADO","reason":"POSTCHECK_OR_BUDGET"}\n            out["state"]="OBSERVED"\n            return out\n        except (sqlite3.Error,ValueError,TypeError,KeyError,AttributeError,DecimalException,OverflowError):\n            return {**out,"state":"NO_VERIFICADO","reason":"QUERY_SCHEMA_CLOCK_OR_BUDGET_UNVERIFIED"}\n        finally:\n            db.set_progress_handler(None,0)\n            db.rollback()\n\n\ndef bounded_admin_exit_diagnostics(path,target_sha256):\n    import hashlib, math\n    from contextlib import closing\n    from datetime import timedelta\n    from bs_instrument_contracts import aware_datetime, utc_microseconds\n    from co_market_sessions_hf6 import BYMA_PAPER_SPOT, TZ, byma_paper_spot_phase\n    started=time.monotonic()\n    deadline=started+.65\n    vm=0\n    def progress():\n        nonlocal vm\n        vm+=1000\n        return int(vm>=40000 or time.monotonic()>=deadline)\n    out={"state":"NO_VERIFICADO","scope":"ORIGINAL_AND_LATEST_RETAINED_ASSESSMENT_CATEGORIES_NOT_CAUSAL_PROOF"}\n    states={"EXIT_PENDING_MARKET_CLOSED","EXIT_PENDING_IDENTITY_MISMATCH","EXIT_PENDING_STALE_QUOTE",\n            "EXIT_PENDING_NO_QUOTE","EXIT_PENDING_NO_LIQUIDITY","EXIT_PENDING_FI_NATIVE_EVIDENCE",\n            "EXIT_DUE","EXIT_PARTIAL","EXIT_PENDING_EXECUTION","EXIT_PENDING_INVALID_LEDGER","WATCH_INVALID_CLOCK"}\n    reasons={"OUTSIDE_PAPER_EXECUTION_WINDOW","MARKET_CLOSED_OR_CALENDAR_UNKNOWN","SESSION_NOT_SUPPORTED",\n             "FI_NATIVE_SIGNED_BOOK2_PENDING","FI_NATIVE_EVIDENCE_REQUIRED","FI_NATIVE_MARKET_SALE_PARTIAL",\n             "FI_NATIVE_SALE_EXACT_PPI_BOOK_PIT_REQUIRED","FI_NATIVE_SALE_EXACT_IOL_BOOK_PIT_REQUIRED",\n             "FI_NATIVE_SALE_STEP_OR_SHARED_BOOK_DEPTH_EXCEEDED","FI_NATIVE_SALE_INSUFFICIENT_EXECUTABLE_DEPTH",\n             "FI_MARKET_SALE_BOOK2_TRUST_UNBOUND","Sin libro del instrumento","Moneda o mercado sin confirmar",\n             "Libro incompatible con el fill original","Sin profundidad de salida","Salida decidida; venta nativa PAPER pendiente"}\n    prices={"BOOK_UNAVAILABLE","THRESHOLDS_UNVERIFIED","STOP_PAPER","TAKE_PROFIT_PAPER","WITHIN_THRESHOLDS"}\n    def categorical(v,allowed):\n        return v if isinstance(v,str) and v in allowed else "NO_VERIFICADO"\n    def close_relation(t):\n        local=t.astimezone(TZ)\n        clock=local.time().replace(tzinfo=None)\n        if clock<BYMA_PAPER_SPOT.regular_open:return "BEFORE_REGULAR_OPEN"\n        if clock<BYMA_PAPER_SPOT.regular_close:return "WITHIN_REGULAR_CLOCK"\n        if clock==BYMA_PAPER_SPOT.regular_close:return "AT_REGULAR_CLOSE"\n        return "AFTER_REGULAR_CLOSE"\n    try:\n        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.15)) as db:\n            db.row_factory=sqlite3.Row\n            db.execute("PRAGMA query_only=ON");db.set_progress_handler(progress,1000)\n            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,131072);db.execute("BEGIN")\n            assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n            ids=db.execute("SELECT paper_id FROM paper_fi_admin_cancellations LIMIT 33").fetchall()\n            assert len(ids)<=32\n            selected=[r[0] for r in ids if hashlib.sha256(r[0].encode()).hexdigest()==target_sha256]\n            assert len(selected)==1\n            pid=selected[0]\n            p=db.execute("SELECT opened_at,closed_at FROM paper_positions WHERE paper_id=? AND status=\'CANCELLED_ADMIN\'",(pid,)).fetchone()\n            x=db.execute("SELECT cause,due_at FROM paper_exit_intents WHERE paper_id=? AND state=\'CANCELLED_ADMIN\'",(pid,)).fetchone()\n            due=aware_datetime(x["due_at"]);opened=aware_datetime(p["opened_at"]);closed=aware_datetime(p["closed_at"])\n            assert opened<=due<=closed\n            out.update(cause=categorical(x["cause"],{"MAX_HOLD_PAPER","EOD_PAPER","STOP_PAPER","TAKE_PROFIT_PAPER"}),\n                       due_vs_regular_close=close_relation(due), due_market_phase=byma_paper_spot_phase(due),\n                       opened_vs_regular_close=close_relation(opened), opened_market_phase=byma_paper_spot_phase(opened),\n                       assessments={})\n            rows=db.execute("SELECT phase,evaluated_at,clock_us,CASE WHEN length(CAST(evidence_json AS BLOB))<=65536 THEN evidence_json END AS evidence_json FROM paper_exit_assessments WHERE paper_id=? LIMIT 3",(pid,)).fetchall()\n            assert len(rows)<=2\n            for r in rows:\n                phase=r["phase"];ev=aware_datetime(r["evaluated_at"])\n                assert phase in ("ORIGINAL","LATEST") and opened<=ev<=closed and utc_microseconds(ev)==r["clock_us"]\n                e=json.loads(r["evidence_json"]);assert isinstance(e,dict)\n                v={"state":categorical(e.get("state"),states),\n                   "reason":categorical(e.get("detail"),reasons),\n                   "price_state":categorical(e.get("price_state"),prices),\n                   "hold_cause":categorical(e.get("hold_cause"),{"MAX_HOLD_PAPER","SCALPING_MAX_HOLD_PAPER"}),\n                   "eod_due":e.get("eod_due") if type(e.get("eod_due")) is bool else None,\n                   "market_phase":byma_paper_spot_phase(ev),\n                   "relative_to_latched_due":"BEFORE" if ev<due else "AT" if ev==due else "AFTER"}\n                if type(e.get("effective_hold_minutes")) in (int,float) and math.isfinite(e["effective_hold_minutes"]) and 0<e["effective_hold_minutes"]<=1440*366:\n                    threshold=opened+timedelta(minutes=e["effective_hold_minutes"])\n                    v["effective_hold_threshold_vs_close"]=close_relation(threshold)\n                    v["evaluated_vs_effective_hold_threshold"]="BEFORE" if ev<threshold else "AT" if ev==threshold else "AFTER"\n                review=e.get("first_max_hold_review") or e.get("max_hold_review")\n                if isinstance(review,dict):\n                    v["max_hold_review_decision"]=categorical(review.get("decision"),{"HOLD","EXIT"})\n                    v["max_hold_review_reason"]=categorical(review.get("reason"),{"FI_REVIEW_REVALIDATED","FI_REVIEW_QUALIFIED"})\n                out["assessments"][phase]=v\n            assert time.monotonic()<deadline and vm<40000 and not db.total_changes and db.in_transaction and db.execute("PRAGMA query_only").fetchone()[0]==1\n            assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n            out["state"]="OBSERVED" if "ORIGINAL" in out["assessments"] else "OBSERVED_PARTIAL"\n    except (AssertionError,ValueError,KeyError,TypeError,IndexError,ArithmeticError,OSError,sqlite3.Error):\n        out["state"]="NO_VERIFICADO";out["reason"]="ASSESSMENT_SCHEMA_CLOCK_OR_BUDGET"\n    return out\n\nreceipt=json.loads(sys.argv[5])\ntarget,plan,approval=sys.argv[6:9]\nout["fi_admin"]=bounded_fi_admin_postdeploy(database_path(),receipt,expected_source_sha=sys.argv[1],\n    expected_source_tree=sys.argv[2],expected_target_sha256=target,expected_plan_sha256=plan,\n    expected_approval_comment_id=approval)\nout["exit_assessment"]=bounded_admin_exit_diagnostics(database_path(),target)\nout["dashboard_sql"]=bounded_fi_admin_dashboard_sql(database_path(),datetime.now(timezone.utc),\n    target_sha256=target,source_sha=sys.argv[1],source_tree=sys.argv[2])\n\n"""Read-only, budgeted last-20 BYMA session evidence census.\n\nThis is a fallible evidence probe, not full historical replay. No source\ndatabase copy or portfolio amounts export. Date-indexed gate ranges and\nclosed roots; per-position ledger validation only within each short snapshot.\nSpecialized journals have no event-time index: read bounded family prefixes\nonly if the complete family/event table fits the cap.\n"""\n\n\ndef bounded_last20_wheels(path, through_day, *, expected_source_sha, expected_source_tree):\n    import json\n    import sqlite3\n    import time\n    import re\n    import os\n    from collections import Counter, defaultdict\n    from datetime import datetime, date, time as clock, timedelta\n    from contextlib import closing\n    from decimal import Decimal\n    from pathlib import Path\n    from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo\n    from bs_instrument_contracts import aware_datetime\n    from co_market_sessions_hf6 import TZ, BYMA_PAPER_SPOT\n    from cd_spot_ledger import partition\n\n    started=time.monotonic(); deadline=started+12.0\n    vm_total=0; VM_MAX=1200000; GATE_CAP=256; CLOSE_CAP=256; FILL_CAP=32; JOURNAL_CAP=512\n    FAMILIES={"ACCIONES","CEDEARS","ETFS","BONOS","LETRAS","OBLIGACIONES",\n              "OPCIONES","FUTUROS","CAUCIONES","FCI"}\n    STRATEGIES={"SPOT_MOMENTUM_BASELINE","SCALPING_BASELINE","FI_BONO_PAPER_V1","FI_LETRA_PAPER_V1",\n                "FI_ON_PAPER_V1","FI_NATIVE_INTRADAY_BONOS_PAPER_V1","FI_NATIVE_INTRADAY_LETRAS_PAPER_V1",\n                "FI_NATIVE_INTRADAY_OBLIGACIONES_PAPER_V1","FI_EVIDENCE_GATED_PAPER_V1",\n                "OPTION_LONG_UNDERLYING_TREND_PAPER_V1","OPTION_EVIDENCE_GATED_PAPER_V1",\n                "futures-dlr-paper-v1","FCI_ARS_EXACT_CLASS_LIQUIDITY_PARKING_V1"}\n    FCI_STATES={"SUBSCRIBE","SUBSCRIBE_REQUESTED","PENDING","NAV_APPLIED","SETTLED","NAV_MARKED","REDEEM_REQUESTED","REDEEMED"}\n    FUTURE_STATES={"OPEN","MARGIN_RESERVED","DAILY_VARIATION","MARGIN_OK","MARGIN_DEFICIT","CLOSE","EXPIRY","ADMIN_CANCEL"}\n    allowed_gate={"HOLD","BLOCKED","BUY","SELL","OPEN","ADMITTED","ALLOWED","ACCEPTED","EXECUTED","OPENED_SIMULATED","EXIT_HANDLED"}\n    allowed_actions={"HOLD","BUY","SELL"}\n    currencies={"ARS","USD","USD_MEP","USD_CCL"}\n    result={"state":"NO_VERIFICADO","scope":"LAST_20_CALENDAR_SESSIONS_OBSERVED_EVIDENCE_ONLY",\n            "read_only":True,"provider_requests":0,"host_mutations":0,\n            "source_sha":expected_source_sha,"source_tree":expected_source_tree,\n            "budget_seconds":12,"vm_cap":VM_MAX,"gate_rows_per_session_cap":GATE_CAP,\n            "closed_root_range_cap":CLOSE_CAP,"fill_rows_per_position_cap":FILL_CAP,\n            "specialized_event_rows_per_family_cap":JOURNAL_CAP,\n            "result_amounts":"NOT_EXPORTED_DIRECTION_ONLY",\n            "pnl_scope":"VALIDATED_FINAL_CLOSED_POSITION_COHORT_NOT_SESSION_REALIZED_CASH_OR_OPEN_PARTIALS",\n            "scanner_cycles":"NO_VERIFICADO_NO_DATE_INDEX_USE_PRIOR_AUDIT",\n            "full_replay":"NO_VERIFICADO_SOURCE_EXTRACT_SIZE_LIMIT_NO_FULL_DB_COPY"}\n\n    def expired():\n        return time.monotonic()>=deadline or vm_total>=VM_MAX\n\n    def need(ok):\n        if not ok:raise ValueError("AUDIT_CONTRACT")\n\n    def decimal(v):\n        d=Decimal(str(v))\n        need(d.is_finite() and abs(d.adjusted())<=100)\n        return d\n\n    def stamp(v):\n        return aware_datetime(v).astimezone(TZ)\n\n    def family(v):\n        return v if isinstance(v,str) and v in FAMILIES else "UNCLASSIFIED"\n\n    def engine(raw):\n        if raw is None:return "UNCLASSIFIED"\n        try:\n            data=json.loads(raw)\n            lineage=data.get("performance_lineage")\n            key=lineage.get("strategy_id") if isinstance(lineage,dict) else None\n            return key if key in STRATEGIES else "UNCLASSIFIED"\n        except (AttributeError,ValueError,TypeError):\n            return "UNCLASSIFIED"\n\n    def local_day(v):\n        return stamp(v).date().isoformat()\n\n    def counter_rows(c,keys):\n        return [dict(zip(keys,k),count=n) for k,n in sorted(c.items())]\n\n    def safe_state(db):\n        row=db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()\n        return row and tuple(row)==("PRODUCTION_PAPER",0) and type(row[1]) is int\n\n    def snapshot():\n        db=sqlite3.connect(Path(path).as_uri()+"?mode=ro",uri=True,timeout=.12)\n        db.row_factory=sqlite3.Row\n        db.execute("PRAGMA query_only=ON")\n        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,131072)\n        return db\n\n    def set_budget(db, seconds, vm_cap):\n        end=min(deadline,time.monotonic()+seconds); vm=0\n        def handler():\n            nonlocal vm,vm_total\n            vm+=1000;vm_total+=1000\n            return int(expired() or vm>=vm_cap or time.monotonic()>=end)\n        db.set_progress_handler(handler,1000)\n        return end\n\n    def indexed(db,sql,args,index, *, join=False):\n        plan=[r[3] for r in db.execute("EXPLAIN QUERY PLAN "+sql,args)]\n        need(any("SEARCH " in x and index in x for x in plan)\n             and not any("TEMP B-TREE" in x or x.startswith("SCAN ") for x in plan))\n        if join:need(any("SEARCH d USING INDEX" in x and "decision_key=?" in x for x in plan))\n        return db.execute(sql,args).fetchall()\n\n    gates_sql="""SELECT g.evaluated_at,g.final_result,\n        CASE WHEN length(CAST(g.decision_key AS BLOB))<=1024 THEN g.decision_key END AS key,\n        CASE WHEN length(CAST(g.symbol AS BLOB))<=80 THEN g.symbol END AS gsym,\n        d.source,d.action,CASE WHEN length(CAST(d.symbol AS BLOB))<=80 THEN d.symbol END AS dsym,d.decided_at,\n        CASE WHEN length(CAST(d.features_json AS BLOB))<=65536 THEN d.features_json END AS features\n        FROM trade_gate_evaluations g INDEXED BY idx_gate_economic_session\n        LEFT JOIN paper_decisions d ON d.decision_key=g.decision_key\n        WHERE julianday(g.evaluated_at)>=julianday(?) AND julianday(g.evaluated_at)<julianday(?)\n        ORDER BY julianday(g.evaluated_at) DESC LIMIT ?"""\n    closed_sql="""SELECT * FROM paper_positions INDEXED BY idx_learning_paper_closed\n        WHERE source=\'PRODUCTION_PAPER\' AND status=\'CLOSED\' AND closed_at>=? AND closed_at<?\n        ORDER BY closed_at,paper_id LIMIT ?"""\n    market_sql="""SELECT observed_at FROM market_snapshots INDEXED BY idx_shadow_snapshot_observed_jd\n        WHERE julianday(observed_at)>=julianday(?) AND julianday(observed_at)<julianday(?) LIMIT 1"""\n\n    def validated_closed(db,p):\n        need(p["currency"] in currencies and p["currency_source"] not in (None,"","LEGACY_ASSUMED_ARS")\n             and family(p["asset_class"]) != "UNCLASSIFIED"\n             and p["close_reason"]!="FI_NATIVE_MATURITY_REVIEWED")\n        # Never silently claim a native payout/maturity is a trading result.\n        # Native market-sale ledger is included only if partition and exact\n        # root/fill economics agree.\n        fills=db.execute("""SELECT * FROM paper_fills INDEXED BY idx_spot_fills_position_side\n             WHERE paper_id=? LIMIT ?""",(p["paper_id"],FILL_CAP+1)).fetchall()\n        need(2<=len(fills)<=FILL_CAP and all(r["source"]=="PRODUCTION_PAPER" and\n             r["side"] in ("BUY_SIMULATED","SELL_SIMULATED") for r in fills))\n        buy=[f for f in fills if f["side"]=="BUY_SIMULATED"]\n        need(len(buy)==1 and stamp(buy[0]["filled_at"])==stamp(p["opened_at"]) and\n             all(decimal(buy[0][a])==decimal(p[b]) for a,b in\n                 (("quantity","quantity"),("price","entry_price"),("costs","entry_cost"))))\n        remaining,slices=partition(db,p)\n        need(remaining is None and bool(slices))\n        pnl=sum((decimal(r["net_pnl"]) for r in slices),Decimal(0))\n        gross=sum((decimal(r["gross_pnl"]) for r in slices),Decimal(0))\n        fees=sum((decimal(r["entry_cost"])+decimal(r["exit_cost"]) for r in slices),Decimal(0))\n        need(pnl==decimal(p["net_pnl"]) and gross==decimal(p["gross_pnl"]) and fees>=0 and\n             gross-fees==pnl and fees==decimal(p["entry_cost"])+decimal(p["exit_cost"]) and\n             stamp(p["opened_at"])<=stamp(p["closed_at"]))\n        return pnl\n\n    try:\n        need(all(isinstance(v,str) and re.fullmatch(r"[0-9a-f]{40}",v) for v in (expected_source_sha,expected_source_tree))\n             and (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==(expected_source_sha,expected_source_tree)\n             and os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED")\n        day=date.fromisoformat(through_day) if isinstance(through_day,str) else through_day\n        need(type(day) is date and day.year in ANIOS_AUDITADOS and day<=datetime.now(TZ).date())\n        days=[]\n        cursor=day\n        while len(days)<20 and cursor.year in ANIOS_AUDITADOS:\n            if es_dia_habil_operativo(cursor):days.append(cursor)\n            cursor-=timedelta(days=1)\n        need(len(days)==20)\n        session_map={d.isoformat():{"session":d.isoformat(),"evidence_state":"NO_VERIFICADO",\n            "market_observation":{"state":"NO_VERIFICADO"},\n            "gate_evaluations":{"state":"NO_VERIFICADO"},\n            "closed_position_cohort":{"state":"NO_VERIFICADO"}} for d in days}\n        result["sessions"]=[session_map[d.isoformat()] for d in sorted(days)]\n        # Most recent first if the overall budget expires. Each day separate\n        # snapshot: no long-running transaction pinning WAL across 20 dates.\n        for d in days:\n            if expired():break\n            entry=session_map[d.isoformat()]\n            start=datetime.combine(d,BYMA_PAPER_SPOT.regular_open,TZ)\n            end=datetime.combine(d,BYMA_PAPER_SPOT.regular_close,TZ)\n            # Gate scope is the regular PAPER clock, not an assumed common\n            # settlement availability across all families. Keep specialized\n            # event dates separately.\n            lo=(start-timedelta(seconds=1)).isoformat()\n            hi=(end+timedelta(seconds=1)).isoformat()\n            try:\n                with closing(snapshot()) as db:\n                    step_end=set_budget(db,.18,25000)\n                    db.execute("BEGIN");need(safe_state(db))\n                    rows=indexed(db,market_sql,(start.isoformat(),end.isoformat()),"idx_shadow_snapshot_observed_jd")\n                    if rows and start<=stamp(rows[0][0])<end:\n                        entry["market_observation"]={"state":"OBSERVED","row_exists":True}\n                    elif not rows:\n                        entry["market_observation"]={"state":"OBSERVED","row_exists":False,\n                            "limitation":"NO_RETAINED_ROW_NOT_PROOF_MARKET_OR_RUNTIME_ABSENT"}\n                    need(safe_state(db) and db.total_changes==0 and time.monotonic()<step_end)\n            except (ValueError,TypeError,KeyError,IndexError,sqlite3.Error):\n                entry["market_observation"]={"state":"NO_VERIFICADO","reason":"INDEX_OR_READ_BUDGET"}\n            try:\n                with closing(snapshot()) as db:\n                    step_end=set_budget(db,.25,50000)\n                    db.execute("BEGIN");need(safe_state(db))\n                    rows=indexed(db,gates_sql,(lo,hi,GATE_CAP+1),"idx_gate_economic_session",join=True)\n                    cap=len(rows)>GATE_CAP;counts=Counter();cov=Counter();matched=0\n                    for r in rows[:GATE_CAP]:\n                        try:\n                            t=stamp(r["evaluated_at"])\n                            if not start<=t<end:\n                                cov["outside_exact_session"]+=1;continue\n                            f="UNCLASSIFIED";eng="UNCLASSIFIED";act="UNCLASSIFIED"\n                            k=r["key"].split(":",4) if isinstance(r["key"],str) else []\n                            if r["source"]=="PRODUCTION_PAPER" and r["dsym"]==r["gsym"] and r["dsym"] is not None and len(k)>=4 and k[1]==r["dsym"] and start<=stamp(r["decided_at"])<end:\n                                matched+=1;f=family(k[2]);eng=engine(r["features"])\n                                act=r["action"] if r["action"] in allowed_actions else "UNCLASSIFIED"\n                            else:cov["unmatched_or_clock"]+=1\n                            if f=="UNCLASSIFIED":cov["family_unverified"]+=1\n                            if eng=="UNCLASSIFIED":cov["engine_unverified"]+=1\n                            gate=r["final_result"] if r["final_result"] in allowed_gate else "UNCLASSIFIED"\n                            if gate=="UNCLASSIFIED":cov["gate_unverified"]+=1\n                            counts[(f,eng,act,gate)]+=1\n                        except (ValueError,TypeError,AttributeError):\n                            cov["invalid_clock"]+=1\n                    need(safe_state(db) and db.total_changes==0 and time.monotonic()<step_end)\n                    entry["gate_evaluations"]={"state":"PARTIAL" if cap or cov["invalid_clock"] or cov["unmatched_or_clock"] or cov["family_unverified"] or cov["engine_unverified"] or cov["gate_unverified"] else "OBSERVED",\n                        "truncated":cap,"sampled_rows":len(rows[:GATE_CAP]),"exact_matched_paper":matched,\n                        "scope":"LATEST_INDEXED_GATE_ROWS_IN_REGULAR_CLOCK_NOT_ALL_SIGNALS_OR_ADMISSIONS",\n                        "coverage":dict(cov),"counts":counter_rows(counts,("family","recorded_strategy","decision_action","gate_result"))}\n            except (ValueError,TypeError,KeyError,IndexError,sqlite3.Error):\n                entry["gate_evaluations"]={"state":"NO_VERIFICADO","reason":"INDEX_OR_READ_BUDGET"}\n            try:\n                with closing(snapshot()) as db:\n                    step_end=set_budget(db,.45,60000)\n                    db.execute("BEGIN");need(safe_state(db))\n                    # Broad text-clock bound, then exact local-date parsing:\n                    # captures valid UTC and offset-form ISO timestamps.\n                    rows=indexed(db,closed_sql,((d-timedelta(days=1)).isoformat(),\n                        (d+timedelta(days=2)).isoformat(),CLOSE_CAP+1),"idx_learning_paper_closed")\n                    cap=len(rows)>CLOSE_CAP\n                    groups=defaultdict(lambda:{"closed_roots":0,"validated":0,"unverified":0,\n                                                 "wins":0,"losses":0,"ties":0,"net":Decimal(0)})\n                    uncertain_clock=0\n                    for p in rows[:CLOSE_CAP]:\n                        if time.monotonic()>=step_end or expired():raise ValueError("BUDGET")\n                        try:\n                            if local_day(p["closed_at"])!=d.isoformat():continue\n                        except (ValueError,TypeError):\n                            uncertain_clock+=1;continue\n                        f=family(p["asset_class"]);eng=engine(p["features_json"])\n                        cur=p["currency"] if p["currency"] in currencies else "UNCLASSIFIED"\n                        g=groups[(f,eng,cur)];g["closed_roots"]+=1\n                        try:\n                            pnl=validated_closed(db,p);g["validated"]+=1;g["net"]+=pnl\n                            g["wins"]+=int(pnl>0);g["losses"]+=int(pnl<0);g["ties"]+=int(pnl==0)\n                        except (ValueError,TypeError,KeyError,IndexError,ArithmeticError):\n                            g["unverified"]+=1\n                    need(safe_state(db) and db.total_changes==0 and time.monotonic()<step_end)\n                    exported=[]\n                    for k,g in sorted(groups.items()):\n                        total_verified=(not cap and not uncertain_clock and not g["unverified"] and\n                            g["validated"]==g["closed_roots"])\n                        net=g.pop("net")\n                        exported.append({"family":k[0],"recorded_strategy":k[1],"currency":k[2],**g,\n                            "net_direction":("GAIN" if net>0 else "LOSS" if net<0 else "FLAT") if total_verified else "NO_VERIFICADO"})\n                    all_clean=not cap and not uncertain_clock and all(not g["unverified"] for g in groups.values())\n                    entry["closed_position_cohort"]={"state":"OBSERVED" if all_clean else "PARTIAL",\n                        "truncated_broad_range":cap,"range_rows":min(CLOSE_CAP,len(rows)),\n                        "invalid_clock_in_range":uncertain_clock,"groups":exported,\n                        "scope":"FINAL_CLOSED_ROOTS_ON_LOCAL_DATE_NOT_DAILY_REALIZED_PNL_OR_PARTIAL_OPEN_ROOTS"}\n            except (ValueError,TypeError,KeyError,IndexError,ArithmeticError,sqlite3.Error):\n                entry["closed_position_cohort"]={"state":"NO_VERIFICADO","reason":"INDEX_OR_RECONCILIATION_BUDGET"}\n            if (entry["gate_evaluations"].get("exact_matched_paper",0)>0 or\n                    any(g["validated"] for g in entry["closed_position_cohort"].get("groups",[]))):\n                entry["evidence_state"]="PAPER_ACTIVITY_RECORDED"\n            elif entry["market_observation"].get("row_exists") is True:\n                entry["evidence_state"]="MARKET_OBSERVATION_RECORDED_PAPER_NOT_VERIFIED"\n            else:\n                entry["evidence_state"]="NO_RETAINED_EVIDENCE_OR_NOT_VERIFIED"\n\n        # Specialized journals only by existing family index; no date scan\n        # across a large source. If the cap is hit, do not report date-zero.\n        result["specialized"]={}\n        for fam,allowed in (("FCI",FCI_STATES),("FUTUROS",FUTURE_STATES)):\n            if expired():\n                result["specialized"][fam]={"state":"NO_VERIFICADO","reason":"OVERALL_BUDGET"};continue\n            try:\n                with closing(snapshot()) as db:\n                    step_end=set_budget(db,.3,50000)\n                    db.execute("BEGIN");need(safe_state(db))\n                    rows=indexed(db,"""SELECT occurred_at,to_state FROM paper_family_lifecycle_events\n                        INDEXED BY idx_paper_family_events_family_lifecycle WHERE family=? LIMIT ?""",\n                        (fam,JOURNAL_CAP+1),"idx_paper_family_events_family_lifecycle")\n                    need(len(rows)<=JOURNAL_CAP)\n                    counts=defaultdict(Counter);bad=0\n                    for r in rows:\n                        try:\n                            dkey=local_day(r["occurred_at"])\n                            if dkey in session_map:\n                                code=r["to_state"] if r["to_state"] in allowed else "UNCLASSIFIED"\n                                if code=="UNCLASSIFIED":bad+=1\n                                counts[dkey][code]+=1\n                        except (ValueError,TypeError):bad+=1\n                    need(safe_state(db) and db.total_changes==0 and time.monotonic()<step_end)\n                    result["specialized"][fam]={"state":"OBSERVED" if not bad else "PARTIAL",\n                        "complete_family_journal_under_cap":True,"invalid_clock":bad,\n                        "scope":"RECORDED_TRANSITIONS_NOT_PROVEN_TRADES_OR_REALIZED_PNL",\n                        "sessions":{d.isoformat():dict(counts[d.isoformat()]) for d in sorted(days)}}\n            except (ValueError,TypeError,KeyError,IndexError,sqlite3.Error):\n                result["specialized"][fam]={"state":"NO_VERIFICADO","reason":"JOURNAL_CAP_INDEX_OR_BUDGET"}\n        if not expired():\n            try:\n                with closing(snapshot()) as db:\n                    step_end=set_budget(db,.3,35000)\n                    db.execute("BEGIN");need(safe_state(db))\n                    # No clock index exists. A bounded table read is permitted\n                    # only if the ENTIRE table fits: never date-zero on prefix.\n                    rows=db.execute("SELECT source,status,opened_at,settled_at FROM paper_cauciones LIMIT ?",(JOURNAL_CAP+1,)).fetchall()\n                    need(len(rows)<=JOURNAL_CAP)\n                    counts=defaultdict(Counter);bad=0\n                    for r in rows:\n                        try:\n                            need(r["source"]=="PRODUCTION_PAPER" and r["status"] in {"OPEN","MATURED","CANCELLED_ADMIN"})\n                            op=local_day(r["opened_at"])\n                            if op in session_map:counts[op]["RECORDED_OPENING"]+=1\n                            if r["status"]=="MATURED":\n                                need(r["settled_at"] and stamp(r["settled_at"])>=stamp(r["opened_at"]))\n                                st=local_day(r["settled_at"])\n                                if st in session_map:counts[st]["RECORDED_MATURITY"]+=1\n                        except (ValueError,TypeError):bad+=1\n                    need(safe_state(db) and db.total_changes==0 and time.monotonic()<step_end)\n                    result["specialized"]["CAUCIONES"]={"state":"OBSERVED" if not bad else "PARTIAL",\n                        "complete_table_under_cap":True,"invalid_rows":bad,\n                        "scope":"RECORDED_OPENING_AND_SETTLEMENT_NOT_REALIZED_PNL",\n                        "sessions":{d.isoformat():dict(counts[d.isoformat()]) for d in sorted(days)}}\n            except (ValueError,TypeError,KeyError,IndexError,sqlite3.Error):\n                result["specialized"]["CAUCIONES"]={"state":"NO_VERIFICADO","reason":"TABLE_CAP_OR_BUDGET"}\n        else:result["specialized"]["CAUCIONES"]={"state":"NO_VERIFICADO","reason":"OVERALL_BUDGET"}\n        # Specialized evidence can establish a recorded operation even when the\n        # scanner/spot ledger has no retained evidence, but not actual full wheel.\n        for fam,v in result["specialized"].items():\n            for dkey,c in v.get("sessions",{}).items():\n                if c and session_map[dkey]["evidence_state"]!="PAPER_ACTIVITY_RECORDED":\n                    session_map[dkey]["evidence_state"]="SPECIALIZED_JOURNAL_ACTIVITY_RECORDED"\n        result["state"]="OBSERVED_PARTIAL_HISTORICAL_CENSUS"\n    except (ValueError,TypeError,KeyError,IndexError,ArithmeticError,sqlite3.Error,OSError):\n        result["state"]="NO_VERIFICADO";result["reason"]="EXACT_RELEASE_CALENDAR_OR_SOURCE_UNVERIFIED"\n    finally:\n        result["elapsed_ms"]=round((time.monotonic()-started)*1000,3)\n        result["vm_steps_upper_approx"]=vm_total\n    return result\n\ntry:\n    out["last20_wheels"]=bounded_last20_wheels(database_path(),"2026-12-22",\n        expected_source_sha=sys.argv[1],expected_source_tree=sys.argv[2])\nexcept Exception as e:\n    # Historical census is optional; its own errors cannot fabricate a\n    # primary exact-target certificate or erase the previously collected one.\n    out["last20_wheels"]={"state":"NO_VERIFICADO","reason":type(e).__name__}\nprint(json.dumps(out,allow_nan=False))\n'
import os,stat,time,math
from datetime import datetime,timezone
from collections import Counter

LOCK_INTERVAL_SECONDS=.25
LOCK_DURATION_SECONDS=20
LOCK_BYTE=120 # local synthetic Linux/POSIX calibration; never write to calibrate production
MAX_PROC_LOCKS_BYTES=1024*1024
MAX_CMDLINE_BYTES=8192
KNOWN_RUNTIME_FLAGS={
 "--exit-reader":"EXIT_READER","--iol-gateway-worker":"IOL_GATEWAY","--candle-worker":"CANDLE",
 "--intraday-scalping-worker":"SCALPING","--notification-worker":"NOTIFICATIONS",
 "--caucion-cash-sweep-worker":"CAUCION","--dynamic-shadow-worker":"SHADOW",
 "--performance-worker":"PERFORMANCE_CAPTURE","--paper-operational-selector":"PAPER_SELECTOR"}
PYTHON_BASENAME=re.compile(r"python(?:[23](?:\.\d+)?)?")
def utcnow():
 return datetime.now(timezone.utc).isoformat()
def safe_read(path,bound):
 with open(path,"rb") as f:
  value=f.read(bound+1)
 if len(value)>bound:raise ValueError("PROC_READ_BOUND")
 return value
def shm_identity(path):
 st=path.lstat()
 if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or path.is_symlink():
  raise ValueError("SHM_PATH_UNVERIFIED")
 return os.major(st.st_dev),os.minor(st.st_dev),st.st_ino
def parse_shm_locks(raw,key):
 # Kernel lock records; waiting records contain -> and do not own a lock.
 found=[]
 for line in raw.decode("ascii").splitlines():
  p=line.split()
  if len(p)!=8 or p[1]=="->":continue
  try:
   major,minor,inode=p[5].split(":")
   if (int(major,16),int(minor,16),int(inode))!=key:continue
   if p[1]!="POSIX" or p[2]!="ADVISORY" or p[3] not in ("READ","WRITE"):continue
   pid=int(p[4]);start=int(p[6]);end=int(p[7]) if p[7]!="EOF" else None
   if pid>0 and start>=0 and (end is None or end>=start):found.append((pid,p[3],start,end))
  except (ValueError,IndexError):continue
 return found
def allowed_role(argv, cwd=None, container="observer"):
 # A relative entrypoint is only trusted inside exact app cwd of the
 # already-verified container. Never infer from a basename in any other cwd.
 if len(argv)<2 or not PYTHON_BASENAME.fullmatch(Path(argv[0]).name):return "UNKNOWN"
 # The exact scheduled observer module command from installed run_iol_job.
 if (container=="observer" and cwd=="/app" and argv[1:4]==["-B","-m","scripts.rc6_iol_shadow_collect"]):
  tail=argv[4:]
  if not tail:return "IOL_SOURCE_COLLECTOR"
  if tail==["--funds-only"]:return "IOL_FCI_COLLECTOR"
  if tail in (["--oauth-health"],["--oauth-health","--verify-rest"]):return "IOL_OAUTH_HEALTH"
 script=argv[1]
 if not script.startswith("/"):
  if cwd!="/app" or script not in {"bf_production_paper_observer.py","bv_paper_runtime.py","o_dashboard.py"}:
   return "UNKNOWN"
  script="/app/"+script
 if container=="dashboard":
  return "DASHBOARD" if script=="/app/o_dashboard.py" and len(argv)==2 else "UNKNOWN"
 if container=="shadow":
  return "SHADOW" if script=="/app/bv_paper_runtime.py" and argv[2:]==["--dynamic-shadow-worker"] else "UNKNOWN"
 if container!="observer":return "UNKNOWN"
 if script=="/app/bf_production_paper_observer.py" and len(argv)==2:return "SCANNER"
 if script=="/app/bv_paper_runtime.py":
  if len(argv)==2:return "CONTROLLER_SUPERVISOR"
  if len(argv)==3:return KNOWN_RUNTIME_FLAGS.get(argv[2],"UNKNOWN")
 return "UNKNOWN"

def verified_app_cwd(proc):
 try:
  cwd=os.stat(proc/"cwd")
  app=os.stat(proc/"root"/"app")
  return "/app" if (cwd.st_dev,cwd.st_ino)==(app.st_dev,app.st_ino) else None
 except OSError:
  return None

def role_for_pid(pid,observer_cgroup):
 try:
  # Rootless host might not see a container PID/cgroup. No guessing then.
  if observer_cgroup is None:return "UNKNOWN"
  proc=Path("/proc")/str(pid)
  if safe_read(proc/"cgroup",8192)!=observer_cgroup:return "UNKNOWN"
  exe=Path(os.readlink(proc/"exe")).name
  if not PYTHON_BASENAME.fullmatch(exe):return "UNKNOWN"
  raw=safe_read(proc/"cmdline",MAX_CMDLINE_BYTES)
  cwd=verified_app_cwd(proc)
  return allowed_role([x.decode("utf8") for x in raw.rstrip(b"\0").split(b"\0")],cwd,"observer")
 except (OSError,ValueError,UnicodeError):return "UNKNOWN"
def lock_census(shm,observer_pid):
 start_wall=utcnow()
 result={"status":"NO_VERIFICADO","scope":"POSIX_ADVISORY_EXACT_SHM_BYTE_120",
    "visibility":"NO_VERIFICADO","duration_limit_seconds":LOCK_DURATION_SECONDS,
    "interval_seconds":LOCK_INTERVAL_SECONDS,"start_utc":start_wall,
    "limitation":"Byte 120 calibrated offhost, not a production calibration. Samples are not continuous hold times; no matched SQLite transaction IDs. No visible reader/writer is not proof of no lock."}
 try:key=shm_identity(shm)
 except (OSError,ValueError):return {**result,"reason":"SHM_IDENTITY_UNVERIFIED"}
 try:
  cg=safe_read(Path("/proc")/str(observer_pid)/"cgroup",8192) if type(observer_pid) is int and observer_pid>0 else None
 except (OSError,ValueError):cg=None
 start=time.monotonic();deadline=start+LOCK_DURATION_SECONDS
 roles=Counter();unknown=0;n=0;no_lock=0;reads=0;ambiguous=0;any_lock=0;errors=0
 segments=[];last_role=None
 while n<80 and time.monotonic()<deadline:
  target=start+n*LOCK_INTERVAL_SECONDS
  if target>time.monotonic():time.sleep(min(target-time.monotonic(),max(0,deadline-time.monotonic())))
  if time.monotonic()>=deadline:break
  n+=1;at=utcnow()
  try:
   if shm_identity(shm)!=key:raise ValueError("SHM_IDENTITY_CHANGED")
   locks=parse_shm_locks(safe_read("/proc/locks",MAX_PROC_LOCKS_BYTES),key)
   any_lock+=bool(locks);reads+=any(mode=="READ" for _,mode,_,_ in locks)
   owners={pid for pid,mode,x,y in locks if mode=="WRITE" and x==LOCK_BYTE and y==LOCK_BYTE}
   if len(owners)>1:ambiguous+=1;role="AMBIGUOUS"
   elif len(owners)==1:
    role=role_for_pid(next(iter(owners)),cg)
    roles[role]+=1
    unknown+=role=="UNKNOWN"
   else:no_lock+=1;role="NO_WRITER_VISIBLE"
  except (OSError,ValueError,UnicodeError):
   errors+=1;role="UNVERIFIED_SAMPLE"
  # Segments are sampling-clock intervals, not physical lock durations.
  if role!=last_role:
   segments.append({"role":role,"first_sample_utc":at,"last_sample_utc":at,"samples":1})
   last_role=role
  else:
   segments[-1]["last_sample_utc"]=at;segments[-1]["samples"]+=1
  if errors:break # fail closed; no further reads with an unverified inode/visibility
 # Never conflate an empty proc view with writer absence.
 try:stable=shm_identity(shm)==key
 except (OSError,ValueError):stable=False
 if stable and not errors and any_lock and not ambiguous:
  result["visibility"]="EXACT_SHM_LOCKS_OBSERVED"
  if roles:result["status"]="OBSERVED"
 result.update(end_utc=utcnow(),elapsed_s=round(time.monotonic()-start,3),
   samples=n,samples_shm_lock_seen=any_lock,samples_read_seen=reads,
   samples_writer_seen=sum(roles.values()),samples_no_writer_visible=no_lock,
   samples_ambiguous=ambiguous,samples_unverified=errors,unknown_role_samples=unknown,
   writer_role_counts=dict(sorted(roles.items())),observer_cgroup_verified=cg is not None,
   segments=segments if stable else [],shm_inode_stable=stable)
 return result

# Resource observation only; no host mutations, process identities or raw paths exported.
import os
import re
import stat
import time
from pathlib import Path


def _bounded_file(path, limit=131072):
    with open(path, 'rb') as file:
        data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError('RESOURCE_FILE_BOUND')
    return data.decode('ascii', 'strict')


def parse_flat(raw, allowed):
    result = {}
    for line in raw.splitlines():
        p = line.split()
        if len(p) >= 2 and p[0].rstrip(':') in allowed:
            value = int(p[1]); assert value >= 0
            result[p[0].rstrip(':')] = value
    return result


def parse_psi(raw):
    result = {}
    for line in raw.splitlines():
        p = line.split()
        if not p or p[0] not in ('some', 'full'):
            continue
        fields = dict(piece.split('=', 1) for piece in p[1:])
        total = int(fields['total']); assert total >= 0
        result[p[0]] = total
    if 'some' not in result:
        raise ValueError('PSI_UNVERIFIED')
    return result


def parse_cpu(raw):
    # Aggregate /proc/stat, no process or CPU identifiers. Guest is already
    # included in user/nice and must not be added again.
    fields=('user','nice','system','idle','iowait','irq','softirq','steal')
    matches=[line.split()[1:] for line in raw.splitlines() if line.startswith('cpu ')]
    if len(matches)!=1 or len(matches[0])<len(fields):raise ValueError('CPU_STAT_UNKNOWN')
    result=dict(zip(fields,map(int,matches[0][:len(fields)])))
    if min(result.values())<0:raise ValueError('CPU_STAT_INVALID')
    return result


def parse_disk(raw, device):
    matches = []
    for line in raw.splitlines():
        p = line.split()
        if len(p) < 14:
            continue
        if (int(p[0]),int(p[1])) != device:
            continue
        a = list(map(int, p[3:14]))
        if min(a) < 0:
            raise ValueError('DISKSTATS_INVALID')
        # Sector units are Linux ABI 512 bytes; times in ms.
        matches.append(dict(reads=a[0], read_bytes=a[2]*512, read_ms=a[3],
                            writes=a[4], write_bytes=a[6]*512, write_ms=a[7],
                            in_flight=a[8], io_ms=a[9], weighted_io_ms=a[10]))
    return matches[0] if len(matches) == 1 else None


def parse_cgroup(raw):
    paths = [line.split(':',2)[2] for line in raw.splitlines() if line.startswith('0::')]
    if len(paths) != 1:
        raise ValueError('CGROUP_V2_UNVERIFIED')
    path = Path(paths[0])
    if not path.is_absolute() or '..' in path.parts or path == Path('/'):
        raise ValueError('CGROUP_SCOPE_UNVERIFIED')
    return Path('/sys/fs/cgroup') / path.relative_to('/')


def parse_cgroup_io(raw):
    sums = {k:0 for k in ('rbytes','wbytes','rios','wios')}
    n=0
    for line in raw.splitlines():
        p = line.split()
        if not p or not re.fullmatch(r'\d+:\d+', p[0]):
            continue
        fields=dict(piece.split('=',1) for piece in p[1:])
        if not all(k in fields for k in sums):
            raise ValueError('CGROUP_IO_UNKNOWN')
        for key in sums:
            v=int(fields[key]); assert v>=0
            sums[key]+=v
        n+=1
    return sums if n else None


def _read_best(fn):
    try:return fn()
    except (OSError, ValueError, KeyError, AssertionError, TypeError, OverflowError):return None


def _db_file_size(path):
    try:
        s=path.lstat()
    except FileNotFoundError:return 0
    if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1:
        raise ValueError('DB_FILE_IDENTITY_UNVERIFIED')
    return s.st_size


def resource_snapshot(db, pids):
    # Counters are cumulative; only deltas from same role/device are useful.
    s=db.lstat()
    assert stat.S_ISREG(s.st_mode) and s.st_nlink==1
    device=(os.major(s.st_dev),os.minor(s.st_dev))
    m= _read_best(lambda:parse_flat(_bounded_file('/proc/meminfo'),
                         ('MemTotal','MemAvailable','SwapTotal','SwapFree')))
    result={'db_device':device,'db_inode':s.st_ino,
            'monotonic_ns':time.monotonic_ns(),
            'psi':{kind:_read_best(lambda k=kind:parse_psi(_bounded_file('/proc/pressure/'+k)))
                   for kind in ('cpu','memory','io')},
            'memory_kib':m,
            'cpu':_read_best(lambda:parse_cpu(_bounded_file('/proc/stat'))),
            'vmstat':_read_best(lambda:parse_flat(_bounded_file('/proc/vmstat'),('pswpin','pswpout'))),
            'disk_device':_read_best(lambda:parse_disk(_bounded_file('/proc/diskstats'),device)),
            'wal_bytes':_read_best(lambda:_db_file_size(db.with_name(db.name+'-wal'))),
            'database_bytes':s.st_size,'roles':{}}
    for role,pid in pids.items():
        cg=_read_best(lambda:parse_cgroup(_bounded_file('/proc/'+str(pid)+'/cgroup',8192))) if type(pid) is int and pid>0 else None
        if cg is None:
            result['roles'][role]=None
            continue
        result['roles'][role]={'_cgroup':str(cg), '_inode':_read_best(lambda:cg.stat().st_ino),
            'cpu':_read_best(lambda:parse_flat(_bounded_file(cg/'cpu.stat'),('usage_usec','nr_throttled','throttled_usec'))),
            'memory_events':_read_best(lambda:parse_flat(_bounded_file(cg/'memory.events'),('high','max','oom','oom_kill'))),
            'memory_current':_read_best(lambda:int(_bounded_file(cg/'memory.current').strip())),
            'io':_read_best(lambda:parse_cgroup_io(_bounded_file(cg/'io.stat')))}
    return result


def _delta(start,end):
    if start is None or end is None or set(start)!=set(end):return None
    values={k:end[k]-start[k] for k in start}
    return values if min(values.values(),default=0)>=0 else None


def resource_delta(before,after):
    if before['db_device']!=after['db_device'] or before['db_inode']!=after['db_inode']:
        return {'status':'NO_VERIFICADO','reason':'DB_IDENTITY_CHANGED'}
    dur=(after['monotonic_ns']-before['monotonic_ns'])/1e9
    if dur <= 0 or dur > 60:
        return {'status':'NO_VERIFICADO','reason':'INTERVAL_UNVERIFIED'}
    psi={}
    for kind,row in before['psi'].items():
        d=_delta(row,after['psi'][kind]); psi[kind]={k:round(v/(dur*1e4),4) for k,v in d.items()} if d is not None else None
    host_ticks=_delta(before['cpu'],after['cpu'])
    host_cpu=None
    if host_ticks and sum(host_ticks.values())>0:
        total=sum(host_ticks.values())
        host_cpu={'busy_excluding_wait_steal_percent':round(100*sum(host_ticks[k] for k in ('user','nice','system','irq','softirq'))/total,4),
                  **{k+'_percent':round(100*host_ticks[k]/total,4) for k in ('idle','iowait','steal')}}
    disk_before,disk_after=before['disk_device'],after['disk_device']
    disk=None
    if disk_before and disk_after:
        disk=_delta({k:v for k,v in disk_before.items() if k!='in_flight'},
                    {k:v for k,v in disk_after.items() if k!='in_flight'})
        if disk is not None:
            disk['mean_activity_percent']=round(disk['io_ms']/dur/10,4)
    roles={}
    for role,a in before['roles'].items():
        b=after['roles'][role]
        if not a or not b or not a['_inode'] or (a['_inode'],a['_cgroup'])!=(b['_inode'],b['_cgroup']):
            roles[role]=None;continue
        roles[role]={'cpu_delta':_delta(a['cpu'],b['cpu']),'memory_events_delta':_delta(a['memory_events'],b['memory_events']),
                     'memory_bytes_start':a['memory_current'],'memory_bytes_end':b['memory_current'],
                     'io_delta':_delta(a['io'],b['io'])}
        cpu=roles[role]['cpu_delta']
        if cpu and 'usage_usec' in cpu:roles[role]['effective_cpu_cores_mean']=round(cpu['usage_usec']/dur/1e6,4)
    memory_ok=all(isinstance(z,dict) and set(z)=={'MemTotal','MemAvailable','SwapTotal','SwapFree'} for z in (before['memory_kib'],after['memory_kib']))
    swap=_delta(before['vmstat'],after['vmstat'])
    complete=(host_cpu is not None and all(v is not None for v in psi.values()) and disk is not None
              and memory_ok and isinstance(swap,dict) and set(swap)=={'pswpin','pswpout'}
              and before['wal_bytes'] is not None and after['wal_bytes'] is not None
              and all(x and all(v is not None for v in x.values()) for x in roles.values()))
    return {'status':'OBSERVED' if complete else 'OBSERVED_PARTIAL',
            'scope':'HOST_AND_VERIFIED_ROLE_DELTAS_NOT_TRANSACTION_CAUSATION','elapsed_s':round(dur,6),
            'host_psi_percent':psi,'host_cpu':host_cpu,'host_memory_kib_start':before['memory_kib'],'host_memory_kib_end':after['memory_kib'],
            'host_swap_page_delta':swap,'exact_db_device_delta':disk,
            'wal_bytes_start':before['wal_bytes'],'wal_bytes_end':after['wal_bytes'],
            'database_bytes_start':before['database_bytes'],'database_bytes_end':after['database_bytes'],
            'roles':roles}


# Narrow, bounded role snapshots; no PID, argv, credential or raw log exported.
def _proc_sample(pid, cgroup, container):
    proc=Path('/proc')/str(pid)
    if parse_cgroup(_bounded_file(proc/'cgroup',8192)) != cgroup:
        raise ValueError('CGROUP_MISMATCH')
    data=_bounded_file(proc/'stat',16384).rsplit(')',1)[1].split()
    cpu_ticks=int(data[11])+int(data[12])
    birth=int(data[19])
    rss_kib=int(data[21])*os.sysconf('SC_PAGE_SIZE')//1024
    argv=safe_read(proc/'cmdline',MAX_CMDLINE_BYTES).rstrip(b'\0').split(b'\0')
    cwd=verified_app_cwd(proc)
    exe=_read_best(lambda:Path(os.readlink(proc/'exe')).name)
    role=(_read_best(lambda:allowed_role([x.decode('utf-8') for x in argv],cwd,container))
          if isinstance(exe,str) and PYTHON_BASENAME.fullmatch(exe) else 'UNKNOWN') or 'UNKNOWN'
    pss=_read_best(lambda:parse_flat(_bounded_file(proc/'smaps_rollup'),('Pss',)).get('Pss'))
    io=_read_best(lambda:parse_flat(_bounded_file(proc/'io',8192),('rchar','wchar','read_bytes','write_bytes')))
    later=_bounded_file(proc/'stat',16384).rsplit(')',1)[1].split()
    if int(later[19])!=birth:raise ValueError('PID_REUSED')
    return (pid,birth),dict(role=role,cpu_ticks=cpu_ticks,rss_kib=rss_kib,pss_kib=pss,io=io)

_old_snapshot=resource_snapshot
_old_delta=resource_delta
def resource_snapshot(db,pids):
    result=_old_snapshot(db,pids)
    processes={}
    visibility={}
    for name, pid in pids.items():
        cg=_read_best(lambda:parse_cgroup(_bounded_file(Path('/proc')/str(pid)/'cgroup',8192)))
        members=_read_best(lambda:[int(x) for x in _bounded_file(cg/'cgroup.procs',8192).split()]) if cg else None
        if members is None or not members or len(members)>64:
            visibility[name]='NO_VERIFICADO'
            continue
        known=0
        for member in members:
            sample=_read_best(lambda:_proc_sample(member,cg,name))
            if sample is not None:
                key,row=sample
                row['container']=name
                processes[key]=row
                known+=1
        visibility[name]='OBSERVED' if known==len(members) else 'PARTIAL'
    result['_processes']=processes
    result['_visibility']=visibility
    return result

def resource_delta(before,after):
    result=_old_delta(before,after)
    span=(after['monotonic_ns']-before['monotonic_ns'])/1e9
    if not 0<span<=60:return result
    old,new=before['_processes'],after['_processes']
    rows=[]
    for key in old.keys()&new.keys():
        x,y=old[key],new[key]
        if x['role']!=y['role'] or x['container']!=y['container']:continue
        if y['cpu_ticks']<x['cpu_ticks']:continue
        rows.append({'role':y['role'],'container':y['container'],
            'cpu_cores_mean':round((y['cpu_ticks']-x['cpu_ticks'])/os.sysconf('SC_CLK_TCK')/span,5),
            'rss_kib_start':x['rss_kib'],'rss_kib_end':y['rss_kib'],
            'pss_kib_start':x['pss_kib'],'pss_kib_end':y['pss_kib'],
            'io_delta':_delta(x['io'],y['io'])})
    result['process_role_census']={'state':'OBSERVED' if rows else 'NO_VERIFICADO',
      'visibility_start':before['_visibility'],'visibility_end':after['_visibility'],
      'processes_new':len(new.keys()-old.keys()),'processes_gone':len(old.keys()-new.keys()),
      'matching_pids_births':len(rows),'rows':sorted(rows,key=lambda x:(-x['cpu_cores_mean'],x['role'])),
      'scope':'TWO_COUNTER_SNAPSHOTS_WITH_EXACT_CGROUP_PID_BIRTH_NOT_SQL_CAUSATION'}
    return result

def bounded_cadence():
    from scripts.rc6_iol_installed_inventory import _scheduler_inventory
    result=_scheduler_inventory()
    active=[r['service_expected'] for r in result['timers'].values() if r.get('active')=='active' and r.get('binding')=='MATCH']
    result={'state':result['state'],'timers':result['timers'],'services':result['services'],
         'observed_units':result['observed_units'],'requested_units':result['requested_units']}
    # Only structured manager metadata, never MESSAGE or environment. No access
    # means NO_VERIFICADO and no inference from an empty journal.
    import subprocess
    if not active or len(active)>34:return result
    try:
        cmd=['/usr/bin/journalctl','--no-pager','--quiet','--output=json',
             '--output-fields=UNIT,MESSAGE_ID,JOB_TYPE,JOB_RESULT,__REALTIME_TIMESTAMP',
             '--since='+ (datetime.now(timezone.utc)-timedelta(hours=24)).strftime('%Y-%m-%d %H:%M:%S UTC'),'--lines=3000']
        for name in active:cmd+=['--unit',name]
        p=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=5,check=False)
        if p.returncode or len(p.stdout)>4*1024*1024:raise ValueError('JOURNAL_UNVERIFIED')
        lines=p.stdout.splitlines();events={name:[] for name in active}
        allowed_ids={'7d4958e842da4a758f6c1cdc7b36dcc5':'STARTING',
                     '39f53479d3a045ac8e11786248231fbf':'STARTED'}
        for line in lines:
            event=json.loads(line)
            unit=event.get('UNIT')
            stamp=event.get('__REALTIME_TIMESTAMP')
            if not isinstance(unit,str) or unit not in events or not isinstance(stamp,str) or not stamp.isdigit():continue
            label=allowed_ids.get(event.get('MESSAGE_ID'))
            if label:events[unit].append({'event':label,'at_utc':datetime.fromtimestamp(int(stamp)/1e6,timezone.utc).isoformat()})
        result['journal']={'status':'OBSERVED_PARTIAL' if any(events.values()) else 'NO_VERIFICADO',
           'lines_seen':len(lines),'capped':len(lines)>=3000,'unit_start_events':events,
           'scope':'VISIBLE_STRUCTURED_START_EVENTS_ONLY_NOT_PROOF_OF_COMPLETE_JOURNAL'}
    except (OSError,ValueError,TypeError,subprocess.SubprocessError):
        result['journal']={'status':'NO_VERIFICADO'}
    return result



_RECEIPT_TOP=("schema","state","phase","source_sha","source_tree","operating_mode","execution_mode",
              "real_orders_sent","ppi_watch_touched","boca_touched")
_ADMIN=("target_sha256","plan_sha256","approval_comment_id","policy","state","count","real_orders_sent",
        "market_sale_created","real_routes_used","writer_reserved_through_retire","fund_prefixes_unchanged_at_commit",
        "verified_after_start","receipt_sha256","predecessor_source_sha","predecessor_source_tree",
        "predecessor_attempt","cancelled_at")
_CONTINUITY=("fund_handoff_policy","predecessor_attempt","predecessor_source_sha","native_events",
              "native_ledger_sha256","pending_native_fund_subscriptions","pending_native_fund_redemptions",
              "settled_native_fund_holdings","paper_book_flat","writer_reserved_through_retire",
              "native_prefixes_verified_after_start")

def receipt_projection(receipt):
    """Only the nonprivate fields the independent read-only validator consumes."""
    a=receipt["fi_admin_cancellation"]; c=receipt["paper_exit_continuity"]
    return {**{k:receipt[k] for k in _RECEIPT_TOP},
            "fi_admin_cancellation":{k:a[k] for k in _ADMIN if k in a},
            "paper_exit_continuity":{k:c[k] for k in _CONTINUITY if k in c}}

def receipt_commitment(receipt):
    return hashlib.sha256(json.dumps(receipt_projection(receipt),sort_keys=True,
                                     separators=(",",":"),allow_nan=False).encode()).hexdigest()

def custody_projection(receipt):
    return {k:receipt[k] for k in ("deferred_incomplete_custody","deferred_recovery_custody","deferred_deploy_continuity")}


def custody_commitment(receipt):
    return hashlib.sha256(json.dumps(custody_projection(receipt),sort_keys=True,
                                     separators=(",",":"),allow_nan=False).encode()).hexdigest()


def verify_physical_custody(manager, state, dbpath):
    """Validate original physical journal, selector seal and image without writes."""
    from scripts.rc6_deferred_incomplete_custody import verify_incomplete_custody
    from scripts.porota_actions_host import validate_deferred_incomplete_receipt
    validate_deferred_incomplete_receipt(state,state)
    assert custody_commitment(state)==EXPECTED_CUSTODY_COMMITMENT
    history=state["deferred_incomplete_custody"]
    images=state["deferred_recovery_custody"]
    current=[]
    observed=[]
    for entry in history:
        plan=entry["plan"]
        proof=verify_incomplete_custody(dbpath,plan=plan,receipt=entry["receipt"])
        assert proof==entry["receipt"]
        matched=[image for image in images if image["source_sha"]==entry["predecessor_sha"] and
                 image["source_tree"]==entry["predecessor_tree"] and image["image_id"]==entry["predecessor_image_id"]]
        assert len(matched)==1 and manager.deferred_image_custody(matched[0])==matched[0]
        result={k:proof[k] for k in ("session","producer_epoch","source_sha","source_tree","plan_sha256",
                "receipt_sha256","raw_sha256","raw_bytes","selector_sha256","selector_bytes","seal_sha",
                "final_sequence","committed_attempts","failed_attempts","captured","processed","backlog",
                "unresolved_sequence","unresolved_reason","seal_complete","bridge_present","learning_complete",
                "decision_effect","source_database_effect","real_orders_sent","provider_requests")}
        result.update(predecessor_image_id=entry["predecessor_image_id"],predecessor_manifest_sha256=matched[0]["release_manifest_sha256"],
                      image_and_manifest_verified=True,original_bytes_verified=True)
        observed.append(result)
        if (entry["candidate_sha"],entry["candidate_tree"])==(SOURCE,TREE):current.append(result)
    assert len(current)==1 and current[0]["plan_sha256"]==EXPECTED_CUSTODY_PLAN
    return {"state":"INCOMPLETE_CUSTODY_VERIFIED","historical_count":len(history),"current":current[0],
            "history":observed,"no_learning_completion_claimed":True,
            "physical_receipt_custody_sha256":EXPECTED_CUSTODY_COMMITMENT,"query_only":True,
            "real_orders_sent":0,"provider_requests":0,"host_mutations":0}


def host():
    """Streamed only under exact rootless identity; no host write."""
    import os,pwd,sys
    if not __debug__:raise RuntimeError("ASSERTIONS_DISABLED")
    u=pwd.getpwuid(os.getuid())
    if u.pw_name!="porotaadmin" or os.getuid()!=os.geteuid():raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source=Path(u.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if not source.is_dir() or any(p.is_symlink() for p in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE,Identity,database_snapshot,read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host
    user=Identity.current()
    with scheduler_lock(user):
        state,_=read_release_state(user)
        assert (state["deployment_sha"],state["source_sha"],state["source_tree"],state["image_id"],
                state["attempt"],state["health"]["orders_guard"])==(PRODUCT,SOURCE,TREE,IMAGE,ATTEMPT,"BLOCKED")
        assert (state["operating_mode"],state["execution_mode"],state["shadow_isolated"],state["real_orders_sent"])==("PRODUCTION_PAPER","SIMULATION",True,0)
        assert receipt_commitment(state)==EXPECTED_RECEIPT_COMMITMENT
        assert custody_commitment(state)==EXPECTED_CUSTODY_COMMITMENT
    manager,verified,_=verified_host(ROOT,user)
    assert state==verified
    roles={};pids={}
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE and not ctr["State"].get("Restarting",False)
        pids[role]=ctr["State"].get("Pid")
        roles[role]={"running":True,"health":ctr["State"].get("Health",{}).get("Status"),
                     "restart_count":ctr.get("RestartCount"),"oom_killed":ctr["State"].get("OOMKilled")}
    dbpath=ROOT/DB_RELATIVE
    assert database_snapshot(dbpath)==state["database"]
    custody=verify_physical_custody(manager,state,dbpath)
    before=_read_best(lambda:resource_snapshot(dbpath,pids))
    locks=lock_census(dbpath.with_name(dbpath.name+"-shm"),pids["observer"])
    after_pids={role:manager.check_role(state,role)["State"].get("Pid") for role in pids}
    after=_read_best(lambda:resource_snapshot(dbpath,after_pids))
    resources=(_read_best(lambda:resource_delta(before,after)) if before and after and pids==after_pids else None)
    if resources is None:resources={"status":"NO_VERIFICADO","reason":"RESOURCE_SNAPSHOT_OR_ROLE_PID_UNVERIFIED"}
    # Actual installed exact receipt projection only, compared against artifact.
    payload=json.dumps(receipt_projection(state),allow_nan=False,separators=(",",":"))
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",
        OBSERVER,SOURCE,TREE,INSTALLED,"postdeploy",payload,TARGET,PLAN,APPROVAL,timeout=45)
    if result.returncode or len(result.stdout)>1024*1024:raise ValueError("OBSERVER_READ_UNVERIFIED")
    output=json.loads(result.stdout)
    assert (output["source_sha"],output["source_tree"],output["real_orders_sent"],output["query_only"],output["phase"])==(SOURCE,TREE,0,True,"postdeploy")
    output["scheduler"]=_read_best(bounded_cadence) or {"state":"NO_VERIFICADO"}
    with scheduler_lock(user):
        final,_=read_release_state(user)
        assert final==state and database_snapshot(dbpath)==state["database"]
    output.update(status="OBSERVED",deployment_sha=PRODUCT,image_id=IMAGE,attempt=ATTEMPT,
        host_mutations=0,provider_requests=0,read_only=True,roles=roles,lock_census=locks,resources=resources,
        deferred_incomplete_custody=custody,
        physical_receipt_projection_sha256=EXPECTED_RECEIPT_COMMITMENT,
        physical_receipt_file_sha256=EXPECTED_RECEIPT_FILE_SHA256)
    return output

def main():
    import os,sys
    if not __debug__:raise RuntimeError("ASSERTIONS_DISABLED")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--phase",choices=("postdeploy",),default="postdeploy")
    for field in ("deployment-sha","source-sha","source-tree","image-id","attempt","target-sha256","plan-sha256","approval-comment-id"):
        parser.add_argument("--"+field,required=True)
    parser.add_argument("--custody-plan-sha256",required=True)
    args=parser.parse_args()
    source_root=Path("installed-code").resolve()
    sys.path.insert(0,str(source_root))
    from scripts.porota_actions_host import connection,ssh_run,validate_runtime_receipt
    raw=args.receipt.read_bytes()
    assert len(raw)<=4*1024*1024
    receipt=json.loads(raw)
    expected={k:getattr(args,k) for k in ("deployment_sha","source_sha","source_tree","image_id","attempt")}
    assert all(re.fullmatch("[a-f0-9]{40}",expected[k]) for k in ("deployment_sha","source_sha","source_tree"))
    assert re.fullmatch("sha256:[a-f0-9]{64}",expected["image_id"]) and re.fullmatch("[1-9][0-9]*-[1-9][0-9]*",expected["attempt"])
    physical=receipt["deployment_phases"]["physical_installation"]
    installed=datetime.fromisoformat(physical["containers_started_at"]).astimezone(timezone.utc).isoformat()
    assert physical["state"]=="DESPLEGADO" and receipt["health"]["orders_guard"]=="BLOCKED"
    assert all(receipt[k]==v for k,v in expected.items()) and receipt["real_orders_sent"]==0
    assert receipt["operating_mode"]=="PRODUCTION_PAPER" and receipt["execution_mode"]=="SIMULATION" and receipt["shadow_isolated"] is True
    admin={"target_sha256":args.target_sha256,"plan_sha256":args.plan_sha256,"approval_comment_id":args.approval_comment_id}
    assert all(re.fullmatch("[a-f0-9]{64}",admin[k]) for k in ("target_sha256","plan_sha256")) and re.fullmatch("[1-9][0-9]*",admin["approval_comment_id"])
    validate_runtime_receipt(receipt,expected,0,fi_admin=admin)
    assert re.fullmatch("[a-f0-9]{64}",args.custody_plan_sha256)
    assert receipt["deferred_deploy_continuity"]["incomplete_plan_sha256"]==args.custody_plan_sha256
    text=Path(__file__).read_text().rsplit("\ndef main():",1)[0]
    # Stream the script, not an installed/planned writer. Exact source hash is
    # pinned by the external workflow before transmission.
    for label,key in (("PRODUCT","deployment_sha"),("SOURCE","source_sha"),("TREE","source_tree"),("IMAGE","image_id"),("ATTEMPT","attempt")):
        text+=f"\n{label}={expected[key]!r}\n"
    for label,value in (("INSTALLED",installed),("TARGET",args.target_sha256),("PLAN",args.plan_sha256),
                        ("APPROVAL",args.approval_comment_id),("EXPECTED_RECEIPT_COMMITMENT",receipt_commitment(receipt)),
                        ("EXPECTED_RECEIPT_FILE_SHA256",hashlib.sha256(raw).hexdigest()),
                        ("EXPECTED_CUSTODY_COMMITMENT",custody_commitment(receipt)),("EXPECTED_CUSTODY_PLAN",args.custody_plan_sha256)):
        text+=f"\n{label}={value!r}\n"
    text+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(e).__name__}))\n"
    result={"status":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=text.encode(),timeout=115)
        if not received.returncode and len(received.stdout)<=4*1024*1024:
            result=json.loads(received.stdout)
    except (ValueError,OSError):pass
    matches=(result.get("status")=="OBSERVED" and result.get("real_orders_sent")==0
             and result.get("fi_admin",{}).get("state")=="VALIDADO_RUNTIME"
             and result.get("deferred_incomplete_custody",{}).get("state")=="INCOMPLETE_CUSTODY_VERIFIED")
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("READ_ONLY",result.get("status"),"FI_ADMIN_RUNTIME_CERTIFIED",matches,"real_orders_sent",result.get("real_orders_sent"))
    # Dashboard-specific and resource subchecks retain their own verdicts.
    # Do not conflate successful target certification with complete UI or whole-wheel certification.
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())
