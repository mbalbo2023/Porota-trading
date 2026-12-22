"""Exact release, bounded host WAL lock sample and candle query plan (READ_ONLY)."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
BASELINE_ZIP_SHA256="791db26dd438beecf593ad52692eb09699148b1ef976f4dd0f9c053f47fd5fda"
BASELINE_RUN=50706805711
BASELINE_ARTIFACT=17398543403
BASELINE={'2026-12-16': {'closed': 39, 'fees': '1430.74', 'fills': 78, 'fills_digest': '8ca0efb309900b8e6d9e2ebc5ed634db9424b16e6f14f0323ef03dd9573563a7', 'net': '-2380.602940', 'positions': 39, 'positions_digest': '1a1c1e667417eb6b04c03ca4339b8e27d713158e1a7e8a7fd711346c702cc79f', 'summary_digest': 'e6a9a16005f09ae0a8a6cccbd756e7575e9c8aa50429e8dd4981793c834fe0ee', 'wins': 1}, '2026-12-17': {'closed': 44, 'fees': '1488.81', 'fills': 91, 'fills_digest': '4e4c8f4f00f7e12900ab22aa40b8c9d0af470c07b6ccc4b6f9247e6529704c7c', 'net': '-1144.487060', 'positions': 44, 'positions_digest': '8b3fa56c523831d77ca6d61ea59b64ce6489c42f134926b357100d83cf93bdbc', 'summary_digest': '05f590673543542b5f3365262bfe3f4e5f1d550856557fe91a4b0c341e090760', 'wins': 1}, '2026-12-18': {'closed': 46, 'fees': '1418.09', 'fills': 95, 'fills_digest': '83e04fa8835b6ecbbf62478d6ff8654c215f50b8670e9ad304f323d85f704239', 'net': '-394.669010', 'positions': 46, 'positions_digest': '04238345fc852771f1a5092750f7806f9e0beaa20410c9e4254e914c0b8aa34e', 'summary_digest': '9dadb8b43145eede2b20e422978c9cf9248171c03da6894e1b371465a8aa5fb4', 'wins': 1}}
OBSERVER = '# Query-only exact identity/safety check and bounded outbox projection.\nimport os,sys,json,sqlite3,time,re\nfrom datetime import datetime,timezone\nfrom cg_paper_workspace import database_path\nassert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"\nassert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==tuple(sys.argv[1:3])\nnow=datetime.now(timezone.utc)\nout={"source_sha":sys.argv[1],"source_tree":sys.argv[2],"phase":sys.argv[4],"query_only":True,\n     "cut_at_utc":now.isoformat(),"real_orders_sent":0,"sqlite_version":sqlite3.sqlite_version}\ndef safe(db,q,args=()):\n    started=time.monotonic()\n    db.set_progress_handler(lambda:int(time.monotonic()-started>.25),500)\n    try:\n        rows=db.execute(q,args).fetchall()\n        return {"state":"OBSERVED","elapsed_ms":round((time.monotonic()-started)*1000,3),"rows":rows}\n    except sqlite3.Error as e:\n        return {"state":"NO_VERIFICADO","sqlite":getattr(e,"sqlite_errorname",None)}\n    finally: db.set_progress_handler(None,0)\nwith sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.15) as db:\n    db.execute("PRAGMA query_only=ON");db.execute("BEGIN")\n    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n    out["telegram"]={}\n    for state in ("PENDING","SENDING","SENT","DEAD"):\n        out["telegram"][state]=safe(db,"SELECT count(*), min(created_at), max(attempts) FROM (SELECT created_at,attempts FROM paper_notification_outbox WHERE state=? LIMIT 1001)",(state,))\n    out["telegram"]["worker"]=safe(db,"SELECT heartbeat_at,CASE WHEN state IN (\'RUNNING\',\'NOT_CONFIGURED\',\'SUPPRESSED_ROUTINE\',\'RETRY\',\'SENT\',\'DEAD\',\'ERROR\') THEN state ELSE \'OTHER\' END,cooldown_until FROM paper_notification_worker WHERE id=1")\n    out["telegram"]["ack_delay_recent"]=safe(db,"SELECT count(*),round(avg((julianday(sent_at)-julianday(created_at))*86400),3),round(max((julianday(sent_at)-julianday(created_at))*86400),3) FROM (SELECT created_at,sent_at FROM paper_notification_outbox WHERE state=\'SENT\' ORDER BY id DESC LIMIT 128)")\n    out["telegram"]["claim_plan"]=safe(db,"EXPLAIN QUERY PLAN SELECT id FROM paper_notification_outbox WHERE state=\'PENDING\' AND julianday(next_attempt_at)<=julianday(?) ORDER BY priority,id LIMIT 1",(now.isoformat(),))\n    out["telegram"]["scope"]="COUNTS_CAPPED_1001_UNORDERED_SUBSET_MIN_MAX_NOT_FULL_HISTORY;_ACK_LAST_128_SENT"\n    out["economic_plan"]=safe(db,"EXPLAIN QUERY PLAN SELECT evaluated_at,final_result,detail_json FROM trade_gate_evaluations ORDER BY id DESC LIMIT 5000")\n\n    # All queries bounded in rows and CPU time; counts are samples unless\n    # explicitly below cap, and never export instrument names or account data.\n    from datetime import time as daytime\n    from zoneinfo import ZoneInfo\n    from collections import Counter\n    day=now.astimezone(ZoneInfo(\'America/Argentina/Buenos_Aires\'))\n    begin=day.replace(hour=0,minute=0,second=0,microsecond=0).isoformat()\n    def aggregate(q,args,columns,cap=256):\n        z=safe(db,q,args)\n        if z[\'state\']!=\'OBSERVED\':return z\n        a=z.pop(\'rows\')\n        counts=Counter(tuple(str(r[i]) if re.fullmatch(r\'[A-Z0-9_]{1,80}\',str(r[i])) else \'OTHER\'\n                             for i in columns) for r in a)\n        return {**z,\'rows_seen\':len(a),\'cap\':cap,\'truncated\':len(a)>cap,\n                \'counts\':[{\'keys\':list(k),\'n\':v} for k,v in sorted(counts.items())]}\n    out[\'business\']={}\n    b=out[\'business\']\n    b[\'family_lifecycle\']=aggregate("SELECT family,state FROM paper_family_lifecycle INDEXED BY idx_paper_family_lifecycle_state LIMIT 257",(),(0,1))\n    b[\'spot_open\']=aggregate("SELECT asset_class,status FROM paper_positions WHERE source=\'PRODUCTION_PAPER\' AND status=\'OPEN\' LIMIT 257",(),(0,1))\n    b[\'futures\']=aggregate("SELECT status FROM paper_future_positions LIMIT 257",(),(0,))\n    b[\'cauciones\']=aggregate("SELECT status FROM paper_cauciones WHERE source=\'PRODUCTION_PAPER\' LIMIT 257",(),(0,))\n    b[\'spot_today_opened\']=aggregate("SELECT asset_class,status FROM paper_positions WHERE source=\'PRODUCTION_PAPER\' AND julianday(opened_at) BETWEEN julianday(?) AND julianday(?) LIMIT 257",(begin,now.isoformat()),(0,1))\n    b[\'spot_today_closed\']=aggregate("SELECT asset_class,status FROM paper_positions WHERE source=\'PRODUCTION_PAPER\' AND julianday(closed_at) BETWEEN julianday(?) AND julianday(?) LIMIT 257",(begin,now.isoformat()),(0,1))\n    recent=safe(db,"SELECT action, decided_at FROM paper_decisions INDEXED BY idx_paper_retrospective_intents WHERE source=\'PRODUCTION_PAPER\' AND action IN (\'BUY\',\'SELL\') ORDER BY id DESC LIMIT 257")\n    tail=recent.pop(\'rows\',[])\n    counts=Counter()\n    invalid_clock=0\n    for action,clock in tail:\n        try:\n            parsed=datetime.fromisoformat(clock)\n            if parsed.tzinfo is None:raise ValueError()\n            if datetime.fromisoformat(begin)<=parsed<=now:\n                counts[action if action in (\'BUY\',\'SELL\') else \'OTHER\']+=1\n        except (TypeError,ValueError):invalid_clock+=1\n    b[\'buy_sell_today_tail\']={**recent,\'scope\':\'LAST_257_ID_ORDER_NOT_FULL_SESSION\',\'tail_rows\':len(tail),\'invalid_clock\':invalid_clock,\'today_counts\':dict(counts)}\n    b[\'hold_blocked_today\']=aggregate("SELECT final_result FROM trade_gate_evaluations INDEXED BY idx_gate_hold_session WHERE final_result IN(\'HOLD\',\'BLOCKED\') AND julianday(evaluated_at) BETWEEN julianday(?) AND julianday(?) LIMIT 257",(begin,now.isoformat()),(0,))\n    b[\'risk_states\']=safe(db,"SELECT currency,state,evaluated_at,latched_at FROM paper_daily_risk WHERE day=? LIMIT 9",(day.date().isoformat(),))\n    b[\'spot_exit_states\']=safe(db,"SELECT p.asset_class,x.state,x.supervised_at FROM paper_positions p LEFT JOIN paper_exit_intents x USING(paper_id) WHERE p.source=\'PRODUCTION_PAPER\' AND p.status=\'OPEN\' LIMIT 33")\n    b[\'fci_pending_dates\']=safe(db,"SELECT f.updated_at,(SELECT MIN(e.occurred_at) FROM paper_family_lifecycle_events e INDEXED BY idx_paper_family_events_family_lifecycle WHERE e.family=\'FCI\' AND e.lifecycle_id=f.lifecycle_id AND e.to_state=\'SUBSCRIBE_REQUESTED\') FROM paper_family_lifecycle f INDEXED BY idx_paper_family_lifecycle_state WHERE f.family=\'FCI\' AND f.state=\'SUBSCRIBE_REQUESTED\' LIMIT 3")\n    b[\'scalping\']=safe(db,"SELECT heartbeat_at,state,selected,successful,failed,points_inserted,confirmed_identities,candidates,real_orders_sent FROM intraday_scalping_worker_state WHERE id=1")\n    f=safe(db,"SELECT event_at,source,CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END FROM paper_events INDEXED BY idx_shadow_event_type_at_jd WHERE event_type=\'FCI_PAPER_TICK\' AND julianday(event_at) BETWEEN julianday(?) AND julianday(?) ORDER BY julianday(event_at) DESC,id DESC LIMIT 1",(begin,now.isoformat()))\n    b[\'fci_tick\']={\'state\':\'NO_VERIFICADO\',\'reason\':\'TICK_ABSENT_OR_INVALID\'}\n    if f.get(\'rows\'):\n        event_at,source,detail=f[\'rows\'][0]\n        try:\n            tick=json.loads(detail)\n            if (source==\'PRODUCTION_PAPER\' and tick.get(\'release\')==list(sys.argv[1:3])\n                and tick.get(\'worker\')==\'caucion_cash_sweep\' and tick.get(\'real_routes_used\')==[]\n                and re.fullmatch(r\'[A-Z][A-Z0-9_]{2,100}\',tick.get(\'code\',\'\'))\n                and tick.get(\'state\') in (\'HOLD\',\'SUBSCRIBE_REQUESTED\',\'PENDING\',\'NAV_APPLIED\',\'NAV_MARKED\',\'SETTLED\',\'REDEEM_REQUESTED\',\'REDEEMED\')):\n                b[\'fci_tick\']={\'state\':\'OBSERVED\',\'event_at\':event_at,\'evaluation_at\':tick.get(\'evaluated_at\'),\n                               \'code\':tick[\'code\'],\'worker_state\':tick[\'state\'],\n                               **{k:tick[k] for k in (\'native_symbols\',\'native_ars\',\'mandated_classes\',\'unevaluated_instruments\',\'truncated_instruments\') if type(tick.get(k)) is int and tick[k]>=0}}\n                b[\'fci_tick\'][\'obligations\']=[{k:v for k,v in row.items() if k in (\'code\',\'lifecycle_state\',\'expected_valuation_date\',\'obligation_clock\',\'obligation_nav\') and isinstance(v,str) and re.fullmatch(r\'[A-Z0-9_-]{1,100}\',v)}\n                    for row in tick.get(\'instrument_results\',[]) if isinstance(row,dict) and row.get(\'lifecycle_state\')==\'SUBSCRIBE_REQUESTED\'][:3]\n        except (TypeError,ValueError):pass\n\n    fci_meta=safe(db,"SELECT f.instrument,e.occurred_at,CASE WHEN json_valid(e.detail_json) THEN json_extract(e.detail_json,\'$.fci_entry_v1.symbol\') END, CASE WHEN json_valid(e.detail_json) THEN json_extract(e.detail_json,\'$.fci_entry_v1.schema\') END FROM paper_family_lifecycle f INDEXED BY idx_paper_family_lifecycle_state JOIN paper_family_lifecycle_events e INDEXED BY idx_paper_family_events_family_lifecycle ON e.lifecycle_id=f.lifecycle_id AND e.family=\'FCI\' AND e.to_state=\'SUBSCRIBE_REQUESTED\' WHERE f.family=\'FCI\' AND f.currency=\'ARS\' AND f.state=\'SUBSCRIBE_REQUESTED\' LIMIT 2")\n    assert db.total_changes==0 and db.in_transaction and db.execute("PRAGMA query_only").fetchone()==(1,)\n    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n\n# One pending FCI obligation, only metadata from installed source; never export NAV, instrument, or account.\nout[\'fci_conflict_lineage\']={\'state\':\'NO_VERIFICADO\'}\ntry:\n    from types import SimpleNamespace\n    from rc6_fund_paper_runtime import _reference,NATIVE_SCHEMA\n    from rc6_fund_nav_history import exact_nav_conflict_receipt,observed_history\n    rows=fci_meta.get(\'rows\',[])\n    if fci_meta.get(\'state\')==\'OBSERVED\' and len(rows)==1:\n        symbol,opened,schema_symbol,schema=rows[0]\n        at=datetime.now(timezone.utc)\n        day=datetime.fromisoformat(opened).astimezone(ZoneInfo(\'America/Argentina/Buenos_Aires\')).date()\n        assert symbol==schema_symbol and schema==NATIVE_SCHEMA\n        ref,_,_= _reference(SimpleNamespace(path=database_path()))\n        read=ref.get(\'fci_nav_reads\',{}).get(symbol,{})\n        hist=ref.get(\'fci_nav_histories\',{}).get(symbol,{})\n        proof=exact_nav_conflict_receipt(read,symbol,\'ARS\',day,at)\n        mark=hist.get(\'marks\',{}).get(day.isoformat(),{})\n        def onlymeta(obj):\n            wanted=(\'state\',\'stage\',\'reason\',\'requested_valuation_date\',\'attempted_at\',\'response_sha256\',\'last_read_at\',\'last_response_sha256\',\'last_read_state\',\'requested_from\',\'requested_to\',\'known_at\',\'conflict_known_at\',\'provider_bar_at\',\'valuation_date\')\n            return {k:v for k,v in obj.items() if k in wanted and isinstance(v,str) and re.fullmatch(r\'[A-Za-z0-9_.:+-]{1,100}\',v)}\n        def counts(diag):\n            wanted=(\'specific_validation_reason\',\'row_count\',\'rows\',\'before_publication_rows\',\'unique_source_clocks\',\'source_rows\',\'distinct_nav_values\',\'non_intraday_nav_values\',\'non_intraday_post_floor_rows\',\'non_intraday_post_floor_nav_values\',\'distinct_class_ids\',\'distinct_settlement_terms\')\n            def project(v):\n                return {k:n for k,n in v.items() if (k in wanted and type(n) is int and 0<=n<=100000) or (k==\'specific_validation_reason\' and isinstance(n,str) and re.fullmatch(r\'[A-Z0-9_]{1,100}\',n))}\n            if not isinstance(diag,dict): return {}\n            layout=diag.get(\'bar_layout\',{})\n            date_rows=[r for r in layout.get(\'dates\',[]) if isinstance(r,dict) and r.get(\'valuation_date\')==day.isoformat()][:1] if isinstance(layout,dict) else []\n            return {**project(diag),\'by_date\':[dict(project(r),fund_profile=project(r.get(\'fund_profile\',{}))) for r in date_rows]}\n        visible=day.isoformat() in observed_history(hist,symbol,\'ARS\',at) if hist else None\n        out[\'fci_conflict_lineage\']={\'state\':\'OBSERVED\',\'opened_at\':opened,\'required_date\':day.isoformat(),\'exact_attempt_conflict\':bool(proof),\'retained_mark_present\':bool(mark),\'observed_mark_usable\':visible,\'mark_conflict_flag\':bool(mark.get(\'conflict_known_at\')),\'read\':onlymeta(read),\'proof\':onlymeta(proof or {}),\'diagnostic\':counts((proof or read).get(\'normalization_diagnostic\',{})),\'mark\':onlymeta(mark),\'history\':onlymeta(hist)}\nexcept (ValueError,AssertionError,TypeError,OSError,KeyError,ImportError,sqlite3.Error) as exc:\n    out[\'fci_conflict_lineage\']={\'state\':\'NO_VERIFICADO\',\'reason\':type(exc).__name__}\n\n# Exact installed native check; output codes/timestamps only, no receipt contents.\nfrom rc6_paper_admission_gate import (paper_admission_check, _iol_t10_state, _read_gate, RUNTIME_V2_RECEIPT, TZ)\nfrom co_market_sessions_hf6 import byma_paper_spot_phase\nat=datetime.now(TZ)\nc=paper_admission_check(now=at)\nout[\'admission\']={\'phase\':byma_paper_spot_phase(at),\'allowed\':c.allowed,\'reason\':c.reason,\n                  \'source\':c.source,\'receipt_at\':c.receipt_at.isoformat() if c.receipt_at else None,\n                  \'t10_state\':c.t10_state,\'checked_at\':at.isoformat()}\ntry:\n    state,_,issued=_iol_t10_state(RUNTIME_V2_RECEIPT,lambda p:_read_gate(p,root_owned=True),\n                                 now=at,candidate=os.environ[\'POROTA_BUILD_SHA\'])\n    out[\'t10\']={\'state\':state,\'receipt_at\':issued.isoformat() if issued else None}\nexcept (OSError,ValueError,TypeError,KeyError) as e:\n    reason=str(e)\n    out[\'t10\']={\'state\':\'NO_VERIFICADO\',\'reason\':reason if re.fullmatch(r\'[A-Z0-9_]{1,100}\',reason) else type(e).__name__}\n# Reuse functions from the physical installed image; never execute the probe\'s\n# main() or issue any IOL request. Existing SQL budgets and query_only apply.\ntry:\n    from scripts.rc6_installed_runtime_metrics import CONTAINER_PROBE\n    ns={\'__name__\':\'rc6_passive_reused_metrics\'}\n    exec(compile(CONTAINER_PROBE,\'<installed-passive-metrics>\',\'exec\'),ns)\n    out[\'hot_metrics\']=ns[\'hot_metrics\']()\n    sha,tree=os.environ[\'POROTA_BUILD_SHA\'],os.environ[\'POROTA_CANDIDATE_TREE_SHA\']\n    controller=ns[\'controller_metrics\'](sha,tree)\n    sel=controller.get(\'workers\',{}).get(\'paper_operational_selector\',{}) if controller.get(\'fresh_within_120s\') else {}\n    selection=ns[\'paper_selection_metrics\'](ns[\'artifact_root\'](ns[\'HOT\'])/\'paper-operational-selection\',sel,sha,tree,database=ns[\'HOT\'])\n    out[\'paper_selection\']=selection\n    out[\'controller\']={k:controller.get(k) for k in (\'state\',\'roles_match\',\'controller_age_s\',\'fresh_within_120s\',\'recorded_at\')}\n    out[\'controller\'][\'workers\']={name:{k:v.get(k) for k in (\'state\',\'pid_alive\',\'started_at\')} for name,v in controller.get(\'workers\',{}).items()}\nexcept (OSError,ValueError,KeyError,TypeError,sqlite3.Error,ImportError) as e:\n    out[\'additional_metrics\']={\'state\':\'NO_VERIFICADO\',\'reason\':type(e).__name__}\n\n\n# Independent bounded query-only family census, no acquisition or mutations.\ntry:\n    from contextlib import closing\n    ns_funnel = {\'__name__\':\'rc6_passive_family_funnel\'}\n    exec(compile(\'# Offline fragment for parent-owned passive runtime probe. No provider/runtime calls.\\n# Invoke bounded_family_funnel(db, cut, source_sha, source_tree) using a dedicated\\n# short-lived mode=ro/query_only SQLite snapshot (or LAST within existing snapshot).\\nfrom collections import Counter, defaultdict\\nfrom datetime import datetime, timedelta, timezone\\nfrom zoneinfo import ZoneInfo\\nimport sqlite3, json, hashlib, time, re\\nDECISION_REASON_LITERALS=frozenset((\\\'A3_ARGENTINA_CLEARING_OFFICIAL\\\', \\\'A3_VISOR_BOUNDED_TRADE_WINDOW_V1\\\', \\\'A3_VISOR_FEED_OR_QUOTE_ABSENT\\\', \\\'A3_VISOR_MINIMUM_EVENT_SPACING_V1\\\', \\\'A3_VISOR_PROFILE_REQUIRED\\\', \\\'A3_VISOR_SEQUENCED\\\', \\\'BASELINE_SCORE_THRESHOLD\\\', \\\'BASELINE_UNAVAILABLE\\\', \\\'BOOK_DEPTH\\\', \\\'BOOK_DEPTH_BEFORE_ENTRY\\\', \\\'BOOK_DEPTH_INVALID\\\', \\\'BOOK_MARK\\\', \\\'BOOK_STALE\\\', \\\'BOOK_TIME_FUTURE\\\', \\\'BOOK_TIME_MISSING\\\', \\\'BOOK_UNAVAILABLE\\\', \\\'CLOCK_REGRESSION\\\', \\\'CLOCK_ROLLBACK\\\', \\\'CLOCK_UNVERIFIED\\\', \\\'CONCURRENT_RISK_BASELINE_UNAVAILABLE\\\', \\\'CONCURRENT_RISK_BUDGET_EXHAUSTED\\\', \\\'CONCURRENT_RISK_NOT_CONFIGURED\\\', \\\'CONCURRENT_RISK_PROJECTION_CHANGED\\\', \\\'CONTRACT_EXECUTION_GRID\\\', \\\'CONTRACT_IDENTITY\\\', \\\'CONTRACT_IDENTITY_INVALID\\\', \\\'CONTRACT_NOT_SIMULATABLE\\\', \\\'CONTRACT_QUOTE_PRICE\\\', \\\'DAILY_RISK_\\\', \\\'DAILY_RISK_BASELINE_UNAVAILABLE\\\', \\\'DAILY_RISK_PROJECTED_LOSS\\\', \\\'DAILY_RISK_PROJECTED_SOFT_STOP\\\', \\\'DAILY_RISK_SOFT_STOP\\\', \\\'DAILY_RISK_STALE_MARKS\\\', \\\'DAILY_RISK_UNKNOWN_CURRENCY\\\', \\\'DAILY_RISK_UNKNOWN_FAMILY\\\', \\\'ECONOMICS_BINDING_NET_REWARD_RISK_INSUFFICIENT\\\', \\\'ECONOMICS_BINDING_RANGE_BELOW_COST\\\', \\\'ECONOMICS_CONTRACT_UNAVAILABLE\\\', \\\'ECONOMICS_MODEL_GATE\\\', \\\'EOD_PAPER\\\', \\\'EOD_POLICY_UNAVAILABLE\\\', \\\'EXIT_\\\', \\\'EXIT_ADMISSION_TRANSACTION_REQUIRED\\\', \\\'EXIT_DUE\\\', \\\'EXIT_HANDLED\\\', \\\'EXIT_PARTIAL\\\', \\\'EXIT_PENDING_\\\', \\\'EXIT_PENDING_COST_CONTRACT\\\', \\\'EXIT_PENDING_EXECUTION\\\', \\\'EXIT_PENDING_FI_NATIVE_EVIDENCE\\\', \\\'EXIT_PENDING_IDENTITY_MISMATCH\\\', \\\'EXIT_PENDING_NO_LIQUIDITY\\\', \\\'EXIT_READER_COVERAGE_EXPIRED\\\', \\\'EXIT_READER_COVERAGE_UNVERIFIED\\\', \\\'EXIT_READER_GATEWAY_CHANGED\\\', \\\'EXIT_READER_PORTFOLIO_CHANGED\\\', \\\'EXIT_UNVERIFIED\\\', \\\'FI_\\\', \\\'FI_BASELINE_UNPRICED\\\', \\\'FI_BOND_DOWNSIDE_BUDGET_RED\\\', \\\'FI_BOND_DURATION_OR_COUPON_EVIDENCE_RED\\\', \\\'FI_BONO_PAPER_V1\\\', \\\'FI_EVIDENCE_CLOCK_INVALID\\\', \\\'FI_EVIDENCE_CONTRACT_ECONOMICS_MISMATCH\\\', \\\'FI_EVIDENCE_DIGEST_INVALID\\\', \\\'FI_EVIDENCE_DIRECTORY_UNAVAILABLE\\\', \\\'FI_EVIDENCE_DUPLICATE_JSON_KEY\\\', \\\'FI_EVIDENCE_EXACT_CONTRACT_REQUIRED\\\', \\\'FI_EVIDENCE_EXACT_IDENTITY_MISSING\\\', \\\'FI_EVIDENCE_EXIT_HORIZON_INVALID\\\', \\\'FI_EVIDENCE_FAMILY_UNSUPPORTED\\\', \\\'FI_EVIDENCE_FILE_PROOF_INVALID\\\', \\\'FI_EVIDENCE_FILE_UNAVAILABLE\\\', \\\'FI_EVIDENCE_FLOW_OBLIGATION_DUPLICATE\\\', \\\'FI_EVIDENCE_FLOW_PROVENANCE_MISMATCH\\\', \\\'FI_EVIDENCE_FLOW_SET_INVALID\\\', \\\'FI_EVIDENCE_GATED_PAPER_V1\\\', \\\'FI_EVIDENCE_HASH_MISMATCH\\\', \\\'FI_EVIDENCE_IDENTITY_AMBIGUOUS\\\', \\\'FI_EVIDENCE_INDEPENDENT_DOCUMENTS_REQUIRED\\\', \\\'FI_EVIDENCE_INPUT_INVALID\\\', \\\'FI_EVIDENCE_JSON_INVALID\\\', \\\'FI_EVIDENCE_MANIFEST_IDENTITY_INVALID\\\', \\\'FI_EVIDENCE_MANIFEST_RECEIPTS_INVALID\\\', \\\'FI_EVIDENCE_NATIVE_PPI_PROVENANCE_REQUIRED\\\', \\\'FI_EVIDENCE_NATIVE_QUOTE_CLOCK_INVALID\\\', \\\'FI_EVIDENCE_NONFINITE_JSON\\\', \\\'FI_EVIDENCE_NOT_YET_KNOWN_OR_EXPIRED\\\', \\\'FI_EVIDENCE_NO_FLOWS_IN_HOLDING_HORIZON\\\', \\\'FI_EVIDENCE_OBJECT_REQUIRED\\\', \\\'FI_EVIDENCE_PATH_INVALID\\\', \\\'FI_EVIDENCE_RECEIPT_IDENTITY_MISMATCH\\\', \\\'FI_EVIDENCE_REFERENCED_DOCUMENT_MISMATCH\\\', \\\'FI_EVIDENCE_RELEASE_ATTESTATION_INVALID\\\', \\\'FI_EVIDENCE_RELEASE_PIN_MISSING\\\', \\\'FI_EVIDENCE_REVIEW_CLOCK_INVALID\\\', \\\'FI_EVIDENCE_SIZE_OR_TYPE_INVALID\\\', \\\'FI_EVIDENCE_SOURCE_OR_OOS_ATTESTATION_INVALID\\\', \\\'FI_EXIT\\\', \\\'FI_EXIT_HORIZON_INVALID\\\', \\\'FI_EXIT_MATURITY_BEFORE_BUY\\\', \\\'FI_EXIT_MODE_UNSUPPORTED\\\', \\\'FI_EXIT_NATIVE_LOT_INVALID\\\', \\\'FI_EXIT_POSITION_MISSING\\\', \\\'FI_EXIT_REDEMPTION_PLAN_REVIEW_MISMATCH\\\', \\\'FI_FAMILY_UNSUPPORTED\\\', \\\'FI_INPUT_PRODUCER_FAILED_CLOSED\\\', \\\'FI_INPUT_PRODUCER_INCOMPLETE\\\', \\\'FI_INPUT_PRODUCER_UNAVAILABLE\\\', \\\'FI_IOL_BOOK_UNVERIFIED\\\', \\\'FI_IOL_ECONOMICS_DIRECTORY_UNAVAILABLE\\\', \\\'FI_IOL_ENTRY_BOOK_OR_TRADE_STALE\\\', \\\'FI_IOL_ENTRY_TRADE_GENERATION_UNVERIFIED\\\', \\\'FI_IOL_ENTRY_TRADE_PROOF_MISMATCH\\\', \\\'FI_IOL_ENTRY_WRONG_MARKET_SESSION\\\', \\\'FI_IOL_EXACT_NOMINAL_CONTRACT_REQUIRED\\\', \\\'FI_IOL_EXACT_VARIANT_UNSUPPORTED\\\', \\\'FI_IOL_FAMILY_UNSUPPORTED\\\', \\\'FI_IOL_GATEWAY_BOOK_ASSET_MISMATCH\\\', \\\'FI_IOL_GATEWAY_BOOK_CAPTURE_CLOCK_UNVERIFIED\\\', \\\'FI_IOL_GATEWAY_BOOK_CROSSED\\\', \\\'FI_IOL_GATEWAY_BOOK_DEPTH_OR_CLOCK_UNVERIFIED\\\', \\\'FI_IOL_GATEWAY_BOOK_OVERSIZE\\\', \\\'FI_IOL_GATEWAY_BOOK_RECEIPT_UNVERIFIED\\\', \\\'FI_IOL_GATEWAY_BOOK_STALE\\\', \\\'FI_IOL_HELD_BOOK_UNVERIFIED\\\', \\\'FI_IOL_HELD_NOMINAL_CONTRACT_MISMATCH\\\', \\\'FI_IOL_MARKET_POLICY_CHANGED_BEFORE_ADMISSION\\\', \\\'FI_IOL_MARKET_POLICY_EXACT_IDENTITY_UNVERIFIED\\\', \\\'FI_IOL_MARKET_POLICY_REVIEW_CLOCK_INVALID\\\', \\\'FI_IOL_MARKET_POLICY_UNVERIFIED\\\', \\\'FI_IOL_NATIVE_NOMINAL_UNITS_INVALID\\\', \\\'FI_IOL_NOMINAL_QUANTITY_GRID_UNVERIFIED\\\', \\\'FI_IOL_PRICE_OR_DEPTH_CONTRACT_CONFLICT\\\', \\\'FI_IOL_PRICE_OR_DEPTH_UNITS_UNVERIFIED\\\', \\\'FI_IOL_QUOTE_BOOK_MISMATCH\\\', \\\'FI_LETRA_PAPER_V1\\\', \\\'FI_LETTER_FIXED_DISCOUNT_REDEMPTION_RED\\\', \\\'FI_MARKET\\\', \\\'FI_MARKET_SALE_BOOK2_TRUST_UNBOUND\\\', \\\'FI_MARKET_SALE_PAPER_COST_UNVERIFIED\\\', \\\'FI_MATURITY_OFFICIAL_EVENT_RECEIPT_PENDING\\\', \\\'FI_MODEL\\\', \\\'FI_MODEL_CHANGED_BEFORE_ADMISSION\\\', \\\'FI_MODEL_EXACT_NOMINAL_VARIANT_REQUIRED\\\', \\\'FI_MODEL_HORIZON_CHANGED_BEFORE_ADMISSION\\\', \\\'FI_MODEL_INPUTS_INVALID\\\', \\\'FI_MODEL_INPUTS_UNAVAILABLE\\\', \\\'FI_MODEL_NOMINAL_CONTRACT_CONFLICT\\\', \\\'FI_MODEL_PAPER_COST_UNVERIFIED\\\', \\\'FI_MODEL_PROPOSAL_BELOW_MINIMUM\\\', \\\'FI_MODEL_PROPOSAL_BROKER_UNVERIFIED\\\', \\\'FI_MODEL_PROPOSAL_INPUT_INVALID\\\', \\\'FI_MODEL_PROPOSAL_POLICY_UNVERIFIED\\\', \\\'FI_MODEL_REFERENCE_INVALID\\\', \\\'FI_MODEL_REFERENCE_OVERSIZE\\\', \\\'FI_MODEL_REFERENCE_UNAVAILABLE\\\', \\\'FI_MODEL_TERMS_CHANGED_BEFORE_ADMISSION\\\', \\\'FI_NATIVE_EVENT_EXIT_ENGINE_NOT_BOUND\\\', \\\'FI_NATIVE_EVIDENCE\\\', \\\'FI_NATIVE_EVIDENCE_REQUIRED\\\', \\\'FI_NATIVE_EXIT_LIFECYCLE_MISMATCH\\\', \\\'FI_NATIVE_INTRADAY_\\\', \\\'FI_NATIVE_INTRADAY_MODEL_CANDIDATE\\\', \\\'FI_NATIVE_MARKET_ENTRY_BASIS_INVALID\\\', \\\'FI_NATIVE_MARKET_ENTRY_EXCEEDS_REVIEWED_OUTLAY\\\', \\\'FI_NATIVE_MARKET_EXIT_PLAN_INVALID\\\', \\\'FI_NATIVE_MARKET_OPENING_LEDGER_REJECTED\\\', \\\'FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY\\\', \\\'FI_NATIVE_MARKET_SALE_PARTIAL\\\', \\\'FI_NATIVE_MATURITY_ENTITLEMENT_UNVERIFIED\\\', \\\'FI_NATIVE_MATURITY_ENTRY_BASIS_INVALID\\\', \\\'FI_NATIVE_MATURITY_EVENT_LEDGER_V1\\\', \\\'FI_NATIVE_MATURITY_LIFECYCLE_MISSING\\\', \\\'FI_NATIVE_MATURITY_OPENING_LEDGER_REJECTED\\\', \\\'FI_NATIVE_MATURITY_PLAN_INVALID\\\', \\\'FI_NATIVE_MATURITY_REVIEWED\\\', \\\'FI_NATIVE_MATURITY_REVIEWED_LOT_EXCEEDS_CAPACITY\\\', \\\'FI_NATIVE_PAPER_MARKET_SALE\\\', \\\'FI_NATIVE_SALE_ATOMIC_RECONCILIATION_FAILED\\\', \\\'FI_NATIVE_SALE_BOOKING_CLOCK_ROLLBACK\\\', \\\'FI_NATIVE_SALE_CALLER_QUOTE_MISMATCH\\\', \\\'FI_NATIVE_SALE_CALLER_TERMS_MISMATCH\\\', \\\'FI_NATIVE_SALE_ECONOMIC_RECONCILIATION_FAILED\\\', \\\'FI_NATIVE_SALE_EVIDENCE_BYTES_REQUIRED\\\', \\\'FI_NATIVE_SALE_EVIDENCE_NOT_CANONICAL\\\', \\\'FI_NATIVE_SALE_EVIDENCE_PIN_MISMATCH\\\', \\\'FI_NATIVE_SALE_EXACT_IOL_BOOK_PIT_REQUIRED\\\', \\\'FI_NATIVE_SALE_EXACT_PPI_BOOK_PIT_REQUIRED\\\', \\\'FI_NATIVE_SALE_EXCEEDS_OWNED_RESIDUAL_VN\\\', \\\'FI_NATIVE_SALE_EXECUTION_PRICE_INVALID\\\', \\\'FI_NATIVE_SALE_FEE_MODEL_RECEIPT_MISMATCH\\\', \\\'FI_NATIVE_SALE_IMMUTABLE_VN_MISSING\\\', \\\'FI_NATIVE_SALE_INSUFFICIENT_EXECUTABLE_DEPTH\\\', \\\'FI_NATIVE_SALE_JOURNAL_OR_DEPTH_CONFLICT\\\', \\\'FI_NATIVE_SALE_LOCKED_POLICY_CHANGED\\\', \\\'FI_NATIVE_SALE_LOCKED_WRITER_ACK_MISMATCH\\\', \\\'FI_NATIVE_SALE_OPEN_LEDGER_MISMATCH\\\', \\\'FI_NATIVE_SALE_OPEN_LOT_REQUIRED\\\', \\\'FI_NATIVE_SALE_ORPHAN_POSITION\\\', \\\'FI_NATIVE_SALE_PAPER_SESSION_NOT_OPEN\\\', \\\'FI_NATIVE_SALE_PAPER_ZERO_ORDERS_REQUIRED\\\', \\\'FI_NATIVE_SALE_POSITION_OR_RECEIPT_INVALID\\\', \\\'FI_NATIVE_SALE_QUOTE_CONTRACT_IDENTITY_CONFLICT\\\', \\\'FI_NATIVE_SALE_REMAINDER_AWAITS_ISSUER_REVIEW\\\', \\\'FI_NATIVE_SALE_REPLAY_CLOCK_ROLLBACK\\\', \\\'FI_NATIVE_SALE_REPLAY_CONFLICT\\\', \\\'FI_NATIVE_SALE_REQUEST_INVALID\\\', \\\'FI_NATIVE_SALE_SCHEMA_MISSING\\\', \\\'FI_NATIVE_SALE_SEED_DRIFT\\\', \\\'FI_NATIVE_SALE_SETTLEMENT_CALENDAR_UNVERIFIED\\\', \\\'FI_NATIVE_SALE_SIGNED_POLICY_MISMATCH\\\', \\\'FI_NATIVE_SALE_SIGNED_REQUEST_MISMATCH\\\', \\\'FI_NATIVE_SALE_SIGNED_VN_EXCEEDED\\\', \\\'FI_NATIVE_SALE_SLIPPAGE_POLICY_INVALID\\\', \\\'FI_NATIVE_SALE_STEP_OR_SHARED_BOOK_DEPTH_EXCEEDED\\\', \\\'FI_NATIVE_SALE_TERMINAL_HAS_RESIDUAL_VN\\\', \\\'FI_NATIVE_SALE_TERMINAL_LEDGER_MISMATCH\\\', \\\'FI_NATIVE_SALE_TERMINAL_WRITE_CONFLICT\\\', \\\'FI_NATIVE_SIGNAL_CHANGED_BEFORE_ADMISSION\\\', \\\'FI_NATIVE_SIGNED_BOOK2_PENDING\\\', \\\'FI_NATIVE_STRATEGY_NOT_BOUND\\\', \\\'FI_NET_EDGE_AFTER_FEES_TOO_LOW\\\', \\\'FI_NOMINAL_CONTRACT_UNVERIFIED\\\', \\\'FI_OFFICIAL_TERMS_UNVERIFIED\\\', \\\'FI_ON_CREDIT_OR_CARRY_EVIDENCE_RED\\\', \\\'FI_ON_DOWNSIDE_BUDGET_RED\\\', \\\'FI_ON_PAPER_V1\\\', \\\'FI_OOS_EDGE_OR_DRAWDOWN_RED\\\', \\\'FI_OOS_INDEPENDENT_PROOF_MISSING\\\', \\\'FI_OOS_SAMPLE_INSUFFICIENT\\\', \\\'FI_OOS_TEMPORAL_LEAKAGE\\\', \\\'FI_PAPER_CANDIDATE_VALIDATED\\\', \\\'FI_PAPER_INPUTS_UNAVAILABLE\\\', \\\'FI_PAPER_MARKET_SALE_MODELED_SETTLEMENT\\\', \\\'FI_PAPER_NO_SELL_TERMINAL_RECEIPT_VERIFIED\\\', \\\'FI_PIT_SCENARIO_MISSING\\\', \\\'FI_PNL_UNPRICED\\\', \\\'FI_RISK_SCENARIO_UNVERIFIED\\\', \\\'FI_SCENARIO_CLOCK_MISMATCH\\\', \\\'FI_SCENARIO_NOT_INDEPENDENT_ENTRY_PROOF\\\', \\\'FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED\\\', \\\'FI_SHADOW_LOT_MISMATCH\\\', \\\'FI_SHADOW_NATIVE_QUOTE_ONLY\\\', \\\'FI_SIGNAL\\\', \\\'FI_SOURCE_ATTESTATION_MISSING\\\', \\\'FI_STRATEGY_RESULT_INVALID\\\', \\\'FI_TERMS_OR_OOS_EVIDENCE_MISSING\\\', \\\'FI_UNSUPPORTED_PAPER_V1\\\', \\\'FI_WAIT_REVIEWED_ISSUER_MATURITY\\\', \\\'FUTURES_ADMISSION\\\', \\\'FUTURES_AI_BINDING_PATH_NOT_VALIDATED\\\', \\\'FUTURES_BINDING_LEARNING_POLICY_NOT_VALIDATED\\\', \\\'FUTURES_BOOK_INVALID\\\', \\\'FUTURES_CAPACITY\\\', \\\'FUTURES_CAPITAL_LIQUIDITY_OR_RISK_INSUFFICIENT\\\', \\\'FUTURES_CONTRACT_REQUIRED\\\', \\\'FUTURES_DISABLED_BY_SCOPE\\\', \\\'FUTURES_EOD_NO_NEW_ENTRIES\\\', \\\'FUTURES_EXACT_COST_MODEL_REQUIRED_FOR_BINDING_ECONOMICS\\\', \\\'FUTURES_EXACT_PAPER_CONTRACT_REQUIRED\\\', \\\'FUTURES_FEE_MODEL_INVALID\\\', \\\'FUTURES_FIXED_COMPONENTS_NOT_EXACT\\\', \\\'FUTURES_INTEGER_CONTRACT_STEP_REQUIRED\\\', \\\'FUTURES_LOCKED\\\', \\\'FUTURES_MARK_EVENT_COLLISION\\\', \\\'FUTURES_NATIVE_WARMUP_INCOMPLETE\\\', \\\'FUTURES_PAPER_OPENED_SIMULATED\\\', \\\'FUTURES_POLICY_AUTHORITY_UNAVAILABLE\\\', \\\'FUTURES_POSITION_ALREADY_OPEN\\\', \\\'FUTURES_PPI_PRIMARY_IDENTITY_REQUIRED\\\', \\\'FUTURES_QUOTE_CONTRACT_IDENTITY_MISMATCH\\\', \\\'FUTURES_RISK_MODEL_INVALID\\\', \\\'FUTURES_SCORE_BELOW_VERSIONED_THRESHOLD\\\', \\\'FUTURES_SESSION_TIME_NAIVE\\\', \\\'FUTURES_SPECIALIZED_DLR_SIGNAL\\\', \\\'FUTURES_SPECIALIZED_SIGNAL_REQUIRED\\\', \\\'FUTURES_SPREAD_TOO_WIDE\\\', \\\'FUTURES_TOTAL_EXPOSURE_CAP\\\', \\\'FUTURES_UNDERLYING_CONCENTRATION_CAP\\\', \\\'INVALID_BOOK\\\', \\\'INVALID_BOOK_TIMESTAMP\\\', \\\'INVALID_INTRADAY_TIMESTAMP\\\', \\\'INVALID_JSON\\\', \\\'INVALID_LEDGER\\\', \\\'INVALID_OR_NAIVE_TIMESTAMP\\\', \\\'INVALID_SCALPING_BOOK\\\', \\\'INVALID_SCALPING_CANDIDATE_TIMESTAMP\\\', \\\'IOL_BOOK_TWO_SIDED_UNVERIFIED\\\', \\\'IOL_CANDLE_QUOTE_MISMATCH\\\', \\\'IOL_CANDLE_TRADE_SAMPLE_HOLD\\\', \\\'IOL_CATALOG_IDENTITY_NOT_ELIGIBLE\\\', \\\'IOL_CATALOG_OBSERVATION_MISMATCH\\\', \\\'IOL_CATALOG_RECEIPT_HOLD\\\', \\\'IOL_DECISION_INPUT_INVALID\\\', \\\'IOL_EXECUTABLE_SOURCE_UNVERIFIED\\\', \\\'IOL_EXIT_BOOK_PERSISTED\\\', \\\'IOL_EXIT_BOOK_SCOPE_CHANGED\\\', \\\'IOL_EXIT_OBSERVATION_ONLY\\\', \\\'IOL_EXIT_SNAPSHOT_RECEIPT_MISMATCH\\\', \\\'IOL_EXIT_WRITER_TRANSACTION_ALREADY_OPEN\\\', \\\'IOL_FRESH_TRADE_SAMPLE_UNAVAILABLE\\\', \\\'IOL_FUTURES_BOOK_UNVERIFIED\\\', \\\'IOL_GATEWAY_TRADE_SERIES\\\', \\\'IOL_INPUT_CLOCK_INVALID\\\', \\\'IOL_INTERVAL_VOLUME_UNVERIFIED\\\', \\\'IOL_LAST_TRADE_EVIDENCE_MISMATCH\\\', \\\'IOL_LAST_TRADE_EVIDENCE_MISSING\\\', \\\'IOL_LAST_TRADE_EVIDENCE_UNVERIFIED\\\', \\\'IOL_LIVE_BOOK\\\', \\\'IOL_MARKET_EVIDENCE_WRONG_SESSION\\\', \\\'IOL_MCP\\\', \\\'IOL_MINIMUM_EVENT_SPACING\\\', \\\'IOL_NEW_REST_CONFIRMATION\\\', \\\'IOL_OPTION_STREAM_TRANSPORT_UNVERIFIED\\\', \\\'IOL_QUOTE_CLOCK_INCONSISTENT\\\', \\\'IOL_RECEIPT_OUTSIDE_DECISION_CUT\\\', \\\'IOL_REST\\\', \\\'IOL_REST_TRADE_SAMPLE\\\', \\\'IOL_SCALPING_\\\', \\\'IOL_SCALPING_CURRENT_MISMATCH\\\', \\\'IOL_SCALPING_EVALUATING\\\', \\\'IOL_SCALPING_GATEWAY_STATUS_UNAVAILABLE\\\', \\\'IOL_SCALPING_MULTIPLE_PRE_SIGNAL_VETOES\\\', \\\'IOL_SCALPING_REST_CONFIRMATION_PENDING\\\', \\\'IOL_SCALPING_REST_TRADE_MISSING\\\', \\\'IOL_SCALPING_SQLITE_CYCLE_INCOMPLETE\\\', \\\'IOL_SCALPING_TRADE_ALREADY_EVALUATED\\\', \\\'IOL_SCALPING_WINDOW_CHANGED\\\', \\\'IOL_SCALPING_WINDOW_WARMING\\\', \\\'IOL_SPECIALIZED_ENTRY_EVIDENCE_REQUIRED\\\', \\\'IOL_WEBSOCKET\\\', \\\'IOL_WINDOW_CLOCK_INCONSISTENT\\\', \\\'IOL_WS_NO_FRESH_CANDIDATES\\\', \\\'IOL_WS_NO_HOT_CANDIDATES\\\', \\\'IOL_WS_PRIORITY\\\', \\\'MARKET_ADMISSION\\\', \\\'MARKET_CLOSED\\\', \\\'MARKET_CLOSED_OR_CALENDAR_UNKNOWN\\\', \\\'MARKET_EXIT\\\', \\\'MARKET_OPEN\\\', \\\'MARKET_SALE\\\', \\\'NATIVE_DECISION\\\', \\\'NATIVE_EOD_HORIZON_UNAVAILABLE\\\', \\\'NATIVE_EXACT_VECTOR\\\', \\\'NATIVE_PAPER_SESSION_POLICY\\\', \\\'NATIVE_QUOTE_ONLY\\\', \\\'NO_GO_PAPER_SCALPING\\\', \\\'OPENING_AUTHORITY\\\', \\\'OPENING_NOT_AUTHORIZED\\\', \\\'OPTION_\\\', \\\'OPTION_CONTRACT\\\', \\\'OPTION_CONTRACT_REQUIRED\\\', \\\'OPTION_CURRENT_SNAPSHOT_LINK_UNVERIFIED\\\', \\\'OPTION_CURRENT_SNAPSHOT_UNVERIFIED\\\', \\\'OPTION_EVIDENCE_GATED_PAPER_V1\\\', \\\'OPTION_IDENTITY\\\', \\\'OPTION_IOL_QUOTE_UNVERIFIED\\\', \\\'OPTION_LONG_UNDERLYING_TREND_PAPER_V1\\\', \\\'OPTION_NATIVE_SIGNAL_CHANGED_BEFORE_ADMISSION\\\', \\\'OPTION_NATIVE_STRATEGY_NOT_BOUND\\\', \\\'OPTION_NATIVE_UNDERLYING_IDENTITY_MISMATCH\\\', \\\'OPTION_PAPER_INPUTS_UNAVAILABLE\\\', \\\'OPTION_STRATEGY_QUANTITY\\\', \\\'OPTION_STRATEGY_QUANTITY_INVALID\\\', \\\'OPTION_TERMS\\\', \\\'OPTION_TERMS_REQUIRED\\\', \\\'OPTION_UNDERLYING_EVIDENCE_MISSING\\\', \\\'PAPER_ADMISSION_GUARD_MISSING\\\', \\\'PAPER_ASSUMED_VN\\\', \\\'PAPER_CONSERVATIVE_CALENDAR\\\', \\\'PAPER_COST_MODEL_NOT_PPI_ACCOUNT_FEE\\\', \\\'PAPER_COST_POLICY_CHANGED_BEFORE_ADMISSION\\\', \\\'PAPER_COST_SCHEDULE_ACCOUNT_UNVERIFIED\\\', \\\'PAPER_CURRENT_RELEASE_REVALIDATED\\\', \\\'PAPER_DAILY_GO_ALREADY_CURRENT\\\', \\\'PAPER_DAILY_LOSS\\\', \\\'PAPER_DECISION_KEY_ALREADY_COMMITTED\\\', \\\'PAPER_DECISION_KEY_INVALID\\\', \\\'PAPER_EMERGENCY_MAX_OPEN_POSITIONS\\\', \\\'PAPER_EOD_POLICY\\\', \\\'PAPER_EQUITY_LEDGER_CHANGED\\\', \\\'PAPER_ESTIMATE_NOT_BROKER_MARGIN\\\', \\\'PAPER_ESTIMATE_NOT_BROKER_TERMS\\\', \\\'PAPER_ETF_COST_RECEIPT_INVALID\\\', \\\'PAPER_ETF_NO_AFFORDABLE_LOT\\\', \\\'PAPER_ETF_STOP_PRICE_NOT_REPRESENTABLE\\\', \\\'PAPER_EVENT_COVERAGE_60S_V1\\\', \\\'PAPER_EXACT_CONTRACT_MISMATCH\\\', \\\'PAPER_EXACT_CONTRACT_NOT_READY\\\', \\\'PAPER_EXACT_CONTRACT_UNAVAILABLE\\\', \\\'PAPER_EXIT_STATE\\\', \\\'PAPER_FILLED_BUY\\\', \\\'PAPER_FILLED_SELL\\\', \\\'PAPER_FI_PROPOSAL_POLICY\\\', \\\'PAPER_FUTURE_\\\', \\\'PAPER_FUTURE_CLOSE\\\', \\\'PAPER_FUTURE_OPEN\\\', \\\'PAPER_HISTORICAL_CANDLE_SHADOW\\\', \\\'PAPER_INTRADAY_BATCH_LIMIT\\\', \\\'PAPER_INTRADAY_FEE_REBATE\\\', \\\'PAPER_INTRADAY_PREOPEN_RECOVERED\\\', \\\'PAPER_INTRADAY_REBATE_ON_SMALLER_LEG\\\', \\\'PAPER_INTRADAY_REVALIDATION_PROBE_FAILED\\\', \\\'PAPER_INTRADAY_SCAN_SECONDS\\\', \\\'PAPER_IOL_COST_RECEIPT_INVALID\\\', \\\'PAPER_MAX_HOLD_MINUTES\\\', \\\'PAPER_MAX_POSITIONS_PER_SECTOR\\\', \\\'PAPER_MODELED_NOT_ACCOUNT_MOVEMENT\\\', \\\'PAPER_ONLY_INDEPENDENT_ADMISSION_REQUIRED\\\', \\\'PAPER_PREOPEN_BUILD_IDENTITY_MISSING\\\', \\\'PAPER_PREOPEN_GATE_UNAVAILABLE\\\', \\\'PAPER_PREOPEN_PROVIDER_MISMATCH\\\', \\\'PAPER_PREOPEN_PROVIDER_UNAVAILABLE\\\', \\\'PAPER_PREOPEN_RECEIPT_CHANGED\\\', \\\'PAPER_PREOPEN_RECEIPT_INVALID\\\', \\\'PAPER_PREOPEN_RECEIPT_UNSAFE\\\', \\\'PAPER_PREOPEN_RELEASE_MISMATCH\\\', \\\'PAPER_PREOPEN_RELEASE_REVALIDATION_INVALID\\\', \\\'PAPER_PREOPEN_TRADE_DAY_MISMATCH\\\', \\\'PAPER_PREOPEN_WINDOW_INVALID\\\', \\\'PAPER_PREVIOUS_SALE_FEE_MISMATCH\\\', \\\'PAPER_REAL_ORDERS_COUNTER_INVALID\\\', \\\'PAPER_REAL_ORDERS_COUNTER_REGRESSION\\\', \\\'PAPER_RELEASE_REVALIDATION\\\', \\\'PAPER_RELEASE_REVALIDATION_CANDIDATE_CHANGED\\\', \\\'PAPER_RELEASE_REVALIDATION_DAILY_GATE_INVALID\\\', \\\'PAPER_RELEASE_REVALIDATION_DAILY_GATE_UNAVAILABLE\\\', \\\'PAPER_RELEASE_REVALIDATION_OUTSIDE_SESSION\\\', \\\'PAPER_RELEASE_REVALIDATION_ROOTLESS_REQUIRED\\\', \\\'PAPER_ROOTLESS_CANONICAL_PATH_REQUIRED\\\', \\\'PAPER_RUNTIME_DATASET_UNTRUSTED\\\', \\\'PAPER_RUNTIME_IDENTITY_UNAVAILABLE\\\', \\\'PAPER_RUNTIME_STATE_NOT_SAFE\\\', \\\'PAPER_RUNTIME_WRITE_LOCK_REQUIRED\\\', \\\'PAPER_SCALPING_MAX_HOLD_MINUTES\\\', \\\'PAPER_SCALPING_MAX_OPEN_POSITIONS\\\', \\\'PAPER_SCALPING_MAX_SPREAD\\\', \\\'PAPER_SCALPING_MIN_NET_MARGIN\\\', \\\'PAPER_SCALPING_MODE\\\', \\\'PAPER_SCALPING_RISK_PER_TRADE\\\', \\\'PAPER_SCALPING_SCORE_THRESHOLD\\\', \\\'PAPER_SCALPING_STOP_LOSS_PCT\\\', \\\'PAPER_SCALPING_TARGET_GAIN_PCT\\\', \\\'PAPER_SETTLEMENT\\\', \\\'PAPER_SPECIALIZED_BUY_DECISION_MISSING\\\', \\\'PAPER_SPECIALIZED_DECISION_KEY_MISMATCH\\\', \\\'PAPER_SPECIALIZED_DECISION_VERIFICATION_FAILED\\\', \\\'PAPER_SPECIALIZED_FROZEN_DECISION_MISMATCH\\\', \\\'PAPER_SPECIALIZED_ROUTE_OR_AUTHORITY_MISMATCH\\\', \\\'PAPER_SPECIALIZED_STRATEGY_EVIDENCE_MISSING\\\', \\\'PAPER_SPOT_CARRY_POLICY\\\', \\\'PAPER_SQLITE_WAL_INIT_FAILED\\\', \\\'PAPER_SQLITE_WAL_REQUIRED\\\', \\\'PAPER_T10_OUTSIDE_SCHEDULE\\\', \\\'PAPER_TRADE_MAX_AGE_SECONDS\\\', \\\'PAPER_V17_CHILD_DATABASE_REPLACED\\\', \\\'PAPER_V2_PREOPEN_ROOT_DIRECTORY_UNTRUSTED\\\', \\\'PAPER_V2_ROOT_GATE_PATH_REQUIRED\\\', \\\'QUOTE_IDENTITY_MISMATCH\\\', \\\'QUOTE_INVALID\\\', \\\'QUOTE_MISSING\\\', \\\'QUOTE_OPENING\\\', \\\'RISK_CHECKED_NEXT_SESSION\\\', \\\'SCALPING_BASELINE\\\', \\\'SCALPING_BOOK_CHANGED_BEFORE_FILL\\\', \\\'SCALPING_BOOK_CONTRACT_CHANGED\\\', \\\'SCALPING_BOOK_CONTRACT_IDENTITY_MISMATCH\\\', \\\'SCALPING_BOOK_CONTRACT_INVALID\\\', \\\'SCALPING_BOOK_DEPTH_UNAVAILABLE\\\', \\\'SCALPING_CANDIDATE_BEFORE_CAPABILITY_RECOVERY\\\', \\\'SCALPING_DIAGNOSTIC_INPUT_INVALID\\\', \\\'SCALPING_ETF_RANGE_EVIDENCE_INVALID\\\', \\\'SCALPING_ETF_RANGE_EVIDENCE_MISMATCH\\\', \\\'SCALPING_ETF_RANGE_EVIDENCE_MISSING\\\', \\\'SCALPING_ETF_RANGE_PENDING_SIZE\\\', \\\'SCALPING_EVENT_RANGE_SCREEN_V1\\\', \\\'SCALPING_EXACT_LOT_UNAVAILABLE\\\', \\\'SCALPING_HF3_NATIVE_V2\\\', \\\'SCALPING_HOT\\\', \\\'SCALPING_INTRADAY_REBATE_POLICY_UNAVAILABLE\\\', \\\'SCALPING_INTRADAY_SOURCE_UNAVAILABLE\\\', \\\'SCALPING_MAX_HOLD_PAPER\\\', \\\'SCALPING_NATIVE_EVIDENCE_CLOCK_INVALID\\\', \\\'SCALPING_NATIVE_EVIDENCE_HASH_INVALID\\\', \\\'SCALPING_NATIVE_EVIDENCE_IDENTITY_MISMATCH\\\', \\\'SCALPING_NATIVE_EVIDENCE_MISMATCH\\\', \\\'SCALPING_NATIVE_EVIDENCE_UNAVAILABLE\\\', \\\'SCALPING_PAPER\\\', \\\'SCALPING_PAPER_FILLED_BUY\\\', \\\'SCALPING_PAPER_PROMOTION\\\', \\\'SCALPING_POSITION_LIMIT\\\', \\\'SCALPING_SCORE_BELOW_THRESHOLD\\\', \\\'SCALPING_STRATEGY_REQUIRED\\\', \\\'SCALPING_VISIBLE_DEPTH_BELOW_CONTRACT_LOT\\\', \\\'SECTOR_BLOCKED\\\', \\\'SECTOR_CONTEXT_UNAVAILABLE_BINDING\\\', \\\'SECTOR_UNVERIFIED\\\', \\\'SESSION_ONLY\\\', \\\'SIGNAL_CANDIDATE\\\', \\\'SIGNAL_EVENT_GAP_EXCESSIVE\\\', \\\'SIGNAL_EVENT_INTERVAL_TOO_SHORT\\\', \\\'SIGNAL_EVENT_SOURCE_STALE\\\', \\\'SIGNAL_EVENT_SPAN_INSUFFICIENT\\\', \\\'SIGNAL_FAMILY\\\', \\\'SIGNAL_HOLD\\\', \\\'SIGNAL_INPUTS\\\', \\\'SIGNAL_NOT_REPEATED\\\', \\\'SIGNAL_REOBSERVED\\\', \\\'SIGNAL_TEMPORAL_CONTRACT\\\', \\\'SIGNAL_TEMPORAL_EVIDENCE_UNVERIFIED\\\', \\\'SIGNAL_TEMPORAL_READY\\\', \\\'SIGNAL_WARMUP\\\', \\\'SPOT_BOOK_CHANGED_BEFORE_FILL\\\', \\\'SPOT_BOOK_DEPTH_CHANGED\\\', \\\'SPOT_BOOK_SOURCE_UNAVAILABLE\\\', \\\'SPOT_EXECUTION_GRID_NOT_KNOWN_OR_EFFECTIVE\\\', \\\'SPOT_MOMENTUM_BASELINE\\\', \\\'SPOT_POSITION_PRICE_GRID_IDENTITY_MISMATCH\\\', \\\'STOP_PAPER\\\', \\\'TAKE_PROFIT_PAPER\\\', \\\'TAKE_PROFIT_SHADOW\\\', \\\'TAKE_PROFIT_SHADOW_ERROR\\\', \\\'TRADE_TIME_FUTURE\\\'))\\n\\nFAMILIES = frozenset(("ACCIONES","BONOS","CEDEARS","ETFS","LETRAS","OBLIGACIONES","OPCIONES"))\\nEXTRA_CODES = frozenset(("OPERATOR_NO_GO_PENDING_EXPLICIT_REARM","EXIT_READER_UNAVAILABLE","EXIT_READER_STALE",\\n "EXIT_SUPERVISOR_UNAVAILABLE","EXIT_SUPERVISOR_STALE","TRADE_STALE","OPEN_POSITION_NEEDS_SUPERVISION_OR_EXIT",\\n "SECTOR_CONCENTRATION_LIMIT_SOBERANO_ARGENTINA","SECTOR_CONCENTRATION_LIMIT_ENERGIA",\\n "IOL_TRADE_QUOTE_MISMATCH","READY","BLOCKED","HOLD","RUNNING","DEGRADED","OBSERVED","NO_VERIFICADO",\\n "OPENED_SIMULATED","BUY","SELL","OK","PASS","FAIL","NATIVE_DECISION","OBSERVATION_ONLY"))\\nCAP=257\\ndef reason(v):\\n    if v is None:return "MISSING"\\n    if isinstance(v,str) and v in DECISION_REASON_LITERALS|EXTRA_CODES:return v\\n    if isinstance(v,str):\\n        return "UNCLASSIFIED_SHA256:"+hashlib.sha256(v.encode()).hexdigest()\\n    return "UNCLASSIFIED_TYPE"\\n\\ndef aware(s):\\n    try:\\n        t=datetime.fromisoformat(s) if isinstance(s,str) else s\\n        return t if isinstance(t,datetime) and t.tzinfo is not None and t.utcoffset() is not None else None\\n    except (TypeError,ValueError,OverflowError):return None\\n\\ndef grouped(counter):\\n    return [{"keys":list(k) if isinstance(k,tuple) else [k],"n":v} for k,v in sorted(counter.items(),key=lambda x:(-x[1],str(x[0])))]\\n\\ndef bounded_family_funnel(db, cut, source_sha, source_tree):\\n    if not db.execute("PRAGMA query_only").fetchone()[0]:\\n        raise ValueError("FUNNEL_QUERY_ONLY_REQUIRED")\\n    cut=aware(cut)\\n    if cut is None: raise ValueError("FUNNEL_CLOCK_REQUIRED")\\n    tz=ZoneInfo("America/Argentina/Buenos_Aires")\\n    day=cut.astimezone(tz).date()\\n    low=cut.astimezone(tz).replace(hour=0,minute=0,second=0,microsecond=0).astimezone(timezone.utc)\\n    start=(low-timedelta(seconds=1)).isoformat()\\n    stop=(cut+timedelta(seconds=1)).isoformat()\\n    overall=time.monotonic()+3.5\\n    result={"scope":"BOUNDED_DAY_GATE_JOIN_AND_16_SCANNER_CYCLES_NOT_FULL_UNIVERSE",\\n      "cut_at":cut.isoformat(),"session_date_art":day.isoformat(),"gate_cap":CAP-1,\\n      "selection_trace":"NOT_RECONSTRUCTED_USE_SEPARATE_VERIFIED_SELECTION_RECEIPT"}\\n    def read(sql, args, *, seconds=.8, vm_cap=160000, plan_check=None):\\n        end=min(overall,time.monotonic()+seconds); vm=0\\n        def progress():\\n            nonlocal vm\\n            vm+=1000\\n            return int(vm>=vm_cap or time.monotonic()>=end)\\n        db.set_progress_handler(progress,1000)\\n        try:\\n            if plan_check is not None:\\n                plan=[row[3] for row in db.execute("EXPLAIN QUERY PLAN "+sql,args)]\\n                if not plan_check(plan):\\n                    return None,"INDEX_PLAN_UNVERIFIED"\\n            rows=db.execute(sql,args).fetchall()\\n            if time.monotonic()>=end:return None,"READ_BUDGET_EXPIRED"\\n            return rows,None\\n        except sqlite3.Error as e:\\n            return None,"SQLITE_INTERRUPT" if getattr(e,"sqlite_errorname",None)=="SQLITE_INTERRUPT" else "SQLITE_UNVERIFIED"\\n        finally: db.set_progress_handler(None,0)\\n    sql="""SELECT g.id,g.evaluated_at,g.final_result,\\n       CASE WHEN length(CAST(g.reason AS BLOB))<=512 THEN g.reason END,\\n       CASE WHEN length(CAST(g.decision_key AS BLOB))<=1024 THEN g.decision_key END,\\n       CASE WHEN length(CAST(g.symbol AS BLOB))<=80 THEN g.symbol END,\\n       d.source,d.action,CASE WHEN length(CAST(d.symbol AS BLOB))<=80 THEN d.symbol END,d.decided_at,\\n       CASE WHEN length(CAST(g.detail_json AS BLOB))<=65536 AND json_valid(g.detail_json) THEN json_extract(g.detail_json,\\\'$.exit_admission.reason\\\') END,\\n       CASE WHEN length(CAST(g.detail_json AS BLOB))<=65536 AND json_valid(g.detail_json) THEN json_extract(g.detail_json,\\\'$.exit_admission.evaluated_at\\\') END,\\n       CASE WHEN length(CAST(g.detail_json AS BLOB))<=65536 AND json_valid(g.detail_json) THEN json_extract(g.detail_json,\\\'$.exit_admission.locked\\\') END\\n       FROM trade_gate_evaluations g INDEXED BY idx_gate_hold_session\\n       LEFT JOIN paper_decisions d ON d.decision_key=g.decision_key\\n       WHERE g.final_result IN(\\\'HOLD\\\',\\\'BLOCKED\\\')\\n       AND julianday(g.evaluated_at) BETWEEN julianday(?) AND julianday(?)\\n       ORDER BY julianday(g.evaluated_at) DESC LIMIT ?"""\\n    def gate_plan(p):\\n        return any("SEARCH g USING INDEX idx_gate_hold_session" in x for x in p) and any("SEARCH d USING INDEX" in x and "decision_key=?" in x for x in p) and not any("TEMP B-TREE" in x or x.startswith("SCAN ") for x in p)\\n    rows,err=read(sql,(start,stop,CAP),seconds=1.1,vm_cap=240000,plan_check=gate_plan)\\n    if rows is None:result["gates"]={"state":"NO_VERIFICADO","reason":err}\\n    else:\\n        counts=Counter(); exits=Counter(); cov=Counter()\\n        for _,at,outcome,why,key,gsym,source,action,dsym,dat,exitwhy,exit_at,locked in rows[:CAP-1]:\\n            when=aware(at)\\n            if when is None:cov["invalid_clock"]+=1;continue\\n            if not low<=when<=cut:cov["outside_exact_cut"]+=1;continue\\n            cov["indexed_day_rows"]+=1\\n            cov["matched_paper" if source=="PRODUCTION_PAPER" else "orphan_decision" if source is None else "non_paper_decision"]+=1\\n            family="UNCLASSIFIED"\\n            parts=key.split(":",4) if isinstance(key,str) else []\\n            if source=="PRODUCTION_PAPER" and isinstance(dsym,str) and dsym==gsym and len(parts)>=4 and parts[1]==dsym and parts[2] in FAMILIES:\\n                family=parts[2]\\n            if family=="UNCLASSIFIED":cov["family_unverified"]+=1\\n            dtime=aware(dat)\\n            if source=="PRODUCTION_PAPER" and (dtime is None or not low<=dtime<=cut):cov["decision_clock_unverified"]+=1\\n            act=action if source=="PRODUCTION_PAPER" and action in {"BUY","HOLD","SELL"} else "UNCLASSIFIED"\\n            counts[(family,act,outcome if outcome in {"HOLD","BLOCKED"} else "UNCLASSIFIED",reason(why))]+=1\\n            if aware(exit_at) is not None and aware(exit_at)<=cut:\\n                exits[(family,act,reason(exitwhy),"LOCKED" if locked==1 else "NOT_LOCKED_OR_UNKNOWN")]+=1\\n                cov["exit_receipt_clock_observed"]+=1\\n            else:cov["exit_receipt_missing_or_unverified"]+=1\\n        result["gates"]={"state":"PARTIAL" if len(rows)>=CAP or cov["invalid_clock"] else "OBSERVED",\\n          "scope":"INDEXED_PARSEABLE_DAY_HOLD_BLOCKED_ALL_RELEASES_GATESTAGE_NOT_CURRENT_RELEASE_PROOF",\\n          "truncated":len(rows)>=CAP,"coverage":dict(cov),"family_action_result_reason":grouped(counts),\\n          "exit_admission_receipts":grouped(exits)}\\n    # Fetch only newest rowid tail; never filter through historical table in SQL.\\n    scanner_sql="""SELECT id,started_at,finished_at,\\n       CASE WHEN length(CAST(detail AS BLOB))<=131072 THEN detail END\\n       FROM universe_cycle_metrics ORDER BY id DESC LIMIT 16"""\\n    cycles,err=read(scanner_sql,(),seconds=1,vm_cap=100000)\\n    if cycles is None:result["scanner"]={"state":"NO_VERIFICADO","reason":err};return result\\n    stats=defaultdict(Counter); identities=defaultdict(set); cause=Counter(); cc=Counter(); latest=None; budget=0; newest_cut=None\\n    for _,ts,finished,raw in cycles:\\n        t=aware(ts); end=aware(finished)\\n        if t is None or end is None or not low<=t<=end<=cut:\\n            cc["clock_outside_or_unverified"]+=1;continue\\n        if not isinstance(raw,str) or "{" not in raw:\\n            cc["detail_missing_or_oversize"]+=1;continue\\n        budget+=len(raw.encode())\\n        if budget>1024*1024:cc["byte_budget_exceeded"]+=1;break\\n        try:\\n            obj=json.loads(raw[raw.index("{"):])\\n            scan=obj["paper_family_scan"]\\n            if (scan.get("source_sha"),scan.get("source_tree"))!=(source_sha,source_tree):\\n                cc["other_release"]+=1;continue\\n            sel,eligible,outs=scan["selected"],scan["eligible"],scan["outcomes"]\\n            valid=lambda d: isinstance(d,dict) and all(k in FAMILIES and type(v) is int and v>=0 for k,v in d.items())\\n            if not valid(sel) or not valid(eligible) or not isinstance(outs,list) or len(outs)>128:raise ValueError()\\n            if any(not isinstance(o,dict) or not isinstance(o.get("request"),list) or len(o["request"])!=3 or o["request"][1] not in FAMILIES for o in outs):raise ValueError()\\n            if Counter(o["request"][1] for o in outs)!=Counter({k:v for k,v in sel.items() if v}):raise ValueError()\\n            requests=[tuple(o["request"]) for o in outs]\\n            if len(set(requests))!=len(requests):raise ValueError()\\n        except (TypeError,ValueError,KeyError,AttributeError):cc["schema_or_plan_unverified"]+=1;continue\\n        if latest is None:latest=eligible;newest_cut=t.isoformat()\\n        cc["cycles_verified"]+=1\\n        for o in outs:\\n            f=o["request"][1]; s=stats[f];s["selected"]+=1\\n            s["reads"]+=int(o.get("read_started") is True or o.get("read_started")==1)\\n            s["fresh_pairs"]+=int(o.get("fresh_pair") is True or o.get("fresh_pair")==1)\\n            cause[(f,reason(o.get("stage")),reason(o.get("first_veto")),reason(o.get("reason")),reason(o.get("gate_veto")),reason(o.get("action")))]+=1\\n            key=o.get("identity")\\n            if isinstance(key,list) and len(key)==5 and all(isinstance(p,str) and p and len(p)<=96 and p not in {"UNKNOWN","NO_VERIFICADO","UNCLASSIFIED"} for p in key) and o["request"]==[key[0],f,key[4]] and key[1]==f:\\n                identities[f].add(tuple(key))\\n            else:s["identity_unverified"]+=1\\n    result["scanner"]={"state":"OBSERVED" if cc["cycles_verified"] and len(cc)==1 else "PARTIAL" if cc["cycles_verified"] else "NO_VERIFICADO",\\n        "scope":"NEWEST_MAX_16_CYCLES_CURRENT_RELEASE_NOT_FULL_UNIVERSE",\\n        "cycles_seen":len(cycles),"coverage":dict(cc),"latest_eligible_at":newest_cut,"latest_cycle_eligible":latest,\\n        "per_family":[{"family":f,**dict(s),"distinct_exact_keys":len(identities[f])} for f,s in sorted(stats.items())],\\n        "stage_first_veto_reason_gate_action":grouped(cause)[:80],"cause_groups_omitted":max(0,len(cause)-80)}\\n    # Exact catalogue lookup only for up to 32 distinct sampled 5keys; no census.\\n    # No key or symbol exported; choose deterministic round-robin family order.\\n    sample=[]\\n    lists={f:iter(sorted(keys)) for f,keys in identities.items()}\\n    while len(sample)<32 and lists:\\n        for f in list(sorted(lists)):\\n            try:sample.append((f,next(lists[f])))\\n            except StopIteration:del lists[f]\\n            if len(sample)>=32:break\\n    catalog=Counter(); lookup_misses=0; queried=0\\n    catalog_sql="""SELECT can_simulate,CASE WHEN length(CAST(status AS BLOB))<=96 THEN status END,checked_at\\n      FROM candidate_identity_v2 WHERE ticker=? AND instrument_type=? AND market=? AND currency=? AND settlement=? LIMIT 2"""\\n    for family,key in sample:\\n        if time.monotonic()>=overall:break\\n        rr,err=read(catalog_sql,key,seconds=.12,vm_cap=20000,plan_check=lambda p:any("SEARCH candidate_identity_v2 USING INDEX" in x and "ticker=?" in x for x in p))\\n        queried+=1\\n        if not rr or len(rr)!=1:lookup_misses+=1;catalog[(family,"NO_VERIFICADO")]+=1;continue\\n        can,status,checked=rr[0]\\n        stamp=aware(checked)\\n        catalog[(family,"CAN_SIMULATE" if can==1 else "BLOCKED" if can==0 else "NO_VERIFICADO",reason(status),"CLOCK_OBSERVED" if stamp is not None and stamp<=cut else "CLOCK_UNVERIFIED")]+=1\\n    result["catalog_sample"]={"state":"OBSERVED" if queried==len(sample) and sample and not lookup_misses else "PARTIAL" if queried else "NO_VERIFICADO",\\n       "scope":"MAX_32_EXACT_FIVEKEYS_FROM_SCANNER_TAIL_NOT_FULL_CATALOG","queried":queried,"planned":len(sample),"missing_or_unverified":lookup_misses,"counts":grouped(catalog)}\\n    return result\\n\\n\',\'<family-funnel>\',\'exec\'),ns_funnel)\n    with closing(sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.15)) as fdb:\n        fdb.execute("PRAGMA query_only=ON")\n        fdb.execute("BEGIN")\n        assert tuple(fdb.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n        out[\'family_funnel\']=ns_funnel[\'bounded_family_funnel\'](fdb,datetime.now(timezone.utc),sys.argv[1],sys.argv[2])\n        assert fdb.total_changes==0 and tuple(fdb.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\nexcept (sqlite3.Error,ValueError,TypeError,KeyError,AssertionError,OSError,ImportError) as exc:\n    out[\'family_funnel\']={\'state\':\'NO_VERIFICADO\',\'reason\':type(exc).__name__}\n\n# Native FI metadata-only observation; no file payload or credentials exported.\ntry:\n    from pathlib import Path\n    f=Path(os.getenv("POROTA_IOL_SHADOW_ROOT",str(database_path().parent.parent/"market")))/"iol_family_reference_latest.json"\n    info=f.stat()\n    out["fi_native_reference"]={"state":"OBSERVED","bytes":info.st_size,"mtime_at":datetime.fromtimestamp(info.st_mtime,timezone.utc).isoformat(),"market_policy_pin_configured":bool(os.getenv("POROTA_FI_IOL_MARKET_POLICY_SHA256"))}\nexcept (OSError,ValueError,OverflowError):out["fi_native_reference"]={"state":"NO_VERIFICADO"}\ntry:\n    from contextlib import closing\n    from zoneinfo import ZoneInfo\n    now2=datetime.now(timezone.utc)\n    local=now2.astimezone(ZoneInfo("America/Argentina/Buenos_Aires"))\n    start=local.replace(hour=0,minute=0,second=0,microsecond=0).isoformat()\n    with closing(sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.15)) as d:\n        d.execute("PRAGMA query_only=ON")\n        d.execute("BEGIN")\n        assert tuple(d.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n        q="""SELECT CASE WHEN length(CAST(detail_json AS BLOB))<=65536 AND json_valid(detail_json) THEN json_extract(detail_json,\'$.specialized_verification.stage\') END,\n        CASE WHEN length(CAST(detail_json AS BLOB))<=65536 AND json_valid(detail_json) THEN json_extract(detail_json,\'$.specialized_verification.reason\') END,\n        CASE WHEN length(CAST(detail_json AS BLOB))<=65536 AND json_valid(detail_json) THEN json_extract(detail_json,\'$.specialized_verification.checked_at\') END\n        FROM trade_gate_evaluations INDEXED BY idx_gate_hold_session WHERE final_result IN(\'HOLD\',\'BLOCKED\') AND julianday(evaluated_at) BETWEEN julianday(?) AND julianday(?) AND reason=\'PAPER_SPECIALIZED_DECISION_VERIFICATION_FAILED\' ORDER BY julianday(evaluated_at) DESC LIMIT 32"""\n        r=safe(d,q,(start,now2.isoformat()))\n        codes={"FI_MODEL_CHANGED_BEFORE_ADMISSION","FI_MODEL_HORIZON_CHANGED_BEFORE_ADMISSION","FI_MODEL_TERMS_CHANGED_BEFORE_ADMISSION","FI_MODEL_PROPOSAL_BROKER_UNVERIFIED","FI_MODEL_PROPOSAL_POLICY_UNVERIFIED","FI_MODEL_PAPER_COST_UNVERIFIED","FI_IOL_ENTRY_BOOK_OR_TRADE_STALE","FI_IOL_ENTRY_TRADE_GENERATION_UNVERIFIED","FI_IOL_ENTRY_TRADE_PROOF_MISMATCH","FI_IOL_ENTRY_WRONG_MARKET_SESSION","FI_IOL_GATEWAY_BOOK_STALE","FI_IOL_GATEWAY_BOOK_CROSSED","FI_IOL_GATEWAY_BOOK_DEPTH_OR_CLOCK_UNVERIFIED","FI_IOL_NATIVE_NOMINAL_UNITS_INVALID","FI_IOL_QUOTE_BOOK_MISMATCH","FI_IOL_HELD_NOMINAL_CONTRACT_MISMATCH","FI_IOL_MARKET_POLICY_UNVERIFIED","FI_IOL_MARKET_POLICY_EXACT_IDENTITY_UNVERIFIED","UNCLASSIFIED","SQLITE_ERROR","SQLITE_BUSY","SQLITE_LOCKED","SQLITE_FULL","SQLITE_IOERR","SQLITE_CORRUPT","INVALID_JSON","IO_ERROR","TYPE_ERROR","MISSING_FIELD"}\n        def checked(v):\n            try:\n                a=datetime.fromisoformat(v);return a.isoformat() if a.tzinfo is not None and a<=now2 else "NO_VERIFICADO"\n            except (TypeError,ValueError):return "NO_VERIFICADO"\n        out["specialized_failures"]={"state":r["state"],"rows":[[s if s in {"FI_MODEL","FI_MARKET","FI_EXIT","CAUCION","FCI","FUTURE","OPTION","ETF","INPUT","UNCLASSIFIED"} else "UNCLASSIFIED", c if c in codes else "UNCLASSIFIED",checked(t)] for s,c,t in r.get("rows",[])],"max_rows":32}\n        assert d.total_changes==0 and tuple(d.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\nexcept (sqlite3.Error,ValueError,TypeError,KeyError,AssertionError,OSError) as exc:out["specialized_failures"]={"state":"NO_VERIFICADO","reason":type(exc).__name__}\n\ndef bounded_admin_spot_eligibility(path, cut):\n    """Diagnostic only: canonical installed planner; never the writer."""\n    from collections import Counter\n    from contextlib import closing\n    from cd_spot_ledger import has_fi_sidecar, plan_open_paper_admin_cancel\n    from rc6_paper_runtime_safety import MAX_OPEN_PER_FAMILY\n    if MAX_OPEN_PER_FAMILY != 32:\n        return {"state":"NO_VERIFICADO","reason":"OPEN_CAP_CHANGED"}\n    deadline=time.monotonic()+3.0\n    vm=0\n    def progress():\n        nonlocal vm\n        vm+=1000\n        return int(vm>=240000 or time.monotonic()>=deadline)\n    reasons={\n      "Posición PAPER no está abierta":"NOT_OPEN",\n      "Anulación PAPER rechaza ventas parciales":"PARTIAL_OR_REALIZED",\n      "Reloj de anulación anterior a apertura":"CUTOFF_BEFORE_ENTRY",\n      "Anulación PAPER exige intención EOD pendiente":"EOD_PENDING_REQUIRED",\n      "Anulación PAPER rechaza venta/recibo existente":"SALE_OR_RECEIVABLE",\n      "Anulación PAPER exige compra original íntegra":"ORIGINAL_BUY_INVALID",\n      "Anulación PAPER requiere conciliación FI separada":"FI_SIDECAR_PRESENT",\n      "Anulación PAPER no borra muestra etiquetada":"EXISTING_LEARNING_LABEL",\n      "Anulación PAPER ya registrada":"ALREADY_CANCELLED",\n      "Ventas sin asignación de cantidad/costo":"SALE_PARTITION_UNVERIFIED",\n      "Cronología de posición inválida":"POSITION_CLOCK_UNVERIFIED",\n    }\n    result={"state":"NO_VERIFICADO","scope":"OPEN_SPOT_CANONICAL_ADMIN_PLANNER_DIAGNOSTIC_ONLY",\n            "cap":32,"read_only":True,"host_mutations":0,"cut_at":cut.isoformat()}\n    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.15)) as db:\n        db.row_factory=sqlite3.Row\n        db.execute("PRAGMA query_only=ON")\n        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 131072)\n        db.set_progress_handler(progress,1000)\n        try:\n            db.execute("BEGIN")\n            def safe_state():\n                row=db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()\n                return row is not None and tuple(row)==("PRODUCTION_PAPER",0) and type(row[1]) is int\n            if not safe_state():\n                result["reason"]="PAPER_ZERO_UNVERIFIED";return result\n            rows=db.execute("SELECT paper_id,source FROM paper_positions WHERE status=\'OPEN\' ORDER BY rowid LIMIT 33").fetchall()\n            if len(rows)>32:\n                result.update(reason="OPEN_CAP_EXCEEDED",open_spot_lower_bound=33);return result\n            result["open_spot"]=len(rows)\n            result["paper_zero_verified"]=True\n            plans=Counter(); intents=Counter(); sidecars=Counter()\n            optional=("paper_fi_native_sales","paper_fi_lots","paper_fi_economic_events","paper_fi_cash_entries")\n            required=("paper_fills","paper_spot_sales","paper_sale_receivables","paper_learning_samples","paper_admin_cancellations")\n            table_names={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type=\'table\' AND name IN ("+",".join("?" for _ in optional+required)+")",optional+required)}\n            if not set(required)<=table_names:\n                result["reason"]="REQUIRED_LEDGER_SCHEMA_MISSING";return result\n            for row in rows:\n                if time.monotonic()>=deadline or vm>=240000:\n                    result["reason"]="READ_BUDGET_EXPIRED";return result\n                pid=row["paper_id"]\n                if not isinstance(pid,str) or not 0<len(pid)<=192 or row["source"]!="PRODUCTION_PAPER":\n                    plans["IDENTITY_OR_SOURCE_UNVERIFIED"]+=1;sidecars["NO_VERIFICADO"]+=1;intents["NO_VERIFICADO"]+=1;continue\n                intent=db.execute("SELECT cause,state FROM paper_exit_intents WHERE paper_id=? LIMIT 2",(pid,)).fetchall()\n                if len(intent)!=1:\n                    intent_group="MISSING_OR_AMBIGUOUS"\n                elif tuple(intent[0])==("EOD_PAPER","EXIT_PENDING_MARKET_CLOSED"):\n                    intent_group="EOD_PENDING_MARKET_CLOSED"\n                elif intent[0][0]=="EOD_PAPER":\n                    intent_group="EOD_OTHER_STATE"\n                else:\n                    intent_group="OTHER_CAUSE"\n                intents[intent_group]+=1\n                sidecars["FI_SIDECAR_PRESENT" if has_fi_sidecar(db,pid) else "FI_SIDECAR_ABSENT"]+=1\n                # Prevent the canonical helper\'s fetchall from reading an unbounded\n                # supporting relation. The fixed list cannot be controlled by DB values.\n                if any(len(db.execute("SELECT 1 FROM "+table+" WHERE paper_id=? LIMIT 257",(pid,)).fetchall())>256\n                       for table in sorted(table_names)):\n                    plans["SUPPORT_CAP_EXCEEDED"]+=1;continue\n                try:\n                    planned=plan_open_paper_admin_cancel(db,pid,cut.isoformat())\n                except (ValueError,TypeError,KeyError,ArithmeticError) as exc:\n                    plans[reasons.get(str(exc),"LEDGER_UNVERIFIED")]+=1\n                else:\n                    plans["ELIGIBLE" if isinstance(planned,dict) and planned.get("paper_id")==pid else "PLAN_UNVERIFIED"]+=1\n            if not safe_state() or db.total_changes!=0 or time.monotonic()>=deadline or vm>=240000:\n                result["reason"]="POSTCHECK_OR_BUDGET_UNVERIFIED";return result\n            result.update(state="OBSERVED",admin_eligible=plans["ELIGIBLE"],\n                admin_ineligible=len(rows)-plans["ELIGIBLE"],plan_reason_counts=dict(plans),\n                eod_intent_counts=dict(intents),fi_sidecar_counts=dict(sidecars))\n            return result\n        except sqlite3.Error:\n            result["reason"]="SQLITE_OR_BUDGET_UNVERIFIED";return result\n        finally:\n            db.set_progress_handler(None,0)\n            db.rollback()\ntry:\n    out["admin_spot_eligibility"]=bounded_admin_spot_eligibility(database_path(),datetime.now(timezone.utc))\nexcept (ValueError,TypeError,KeyError,AttributeError,ImportError,OSError,ArithmeticError) as exc:\n    out["admin_spot_eligibility"]={"state":"NO_VERIFICADO","reason":"CANONICAL_PROBE_UNVERIFIED"}\n\n"""Local read-only fragment. Call only with a hash-verified candidate planner."""\ndef bounded_fi_admin_probe(path, cut, planner=None):\n    import hashlib\n    from collections import Counter\n    from contextlib import closing\n    from datetime import datetime,timezone\n    import sqlite3, time, re\n    deadline=time.monotonic()+3\n    vm=0\n    def progress():\n        nonlocal vm\n        vm+=1000\n        return int(vm>=240000 or time.monotonic()>=deadline)\n    def expired():\n        return vm>=240000 or time.monotonic()>=deadline\n    relations={\n      "seed":"paper_fi_lots","economic_event":"paper_fi_economic_events",\n      "cash_entry":"paper_fi_cash_entries","native_sale":"paper_fi_native_sales",\n      "native_maturity":"paper_fi_native_maturities","spot_sale":"paper_spot_sales",\n      "receivable":"paper_sale_receivables","fill":"paper_fills",\n      "learning":"paper_learning_samples","witness":"paper_fi_sale_witness_handoff",\n      "exit_intent":"paper_exit_intents","exit_trigger":"paper_exit_triggers",\n      "old_admin_receipt":"paper_admin_cancellations","fi_admin_receipt":"paper_fi_admin_cancellations",\n    }\n    result={"state":"NO_VERIFICADO","scope":"EXACT_SINGLE_OPEN_PAPER_ON_ADMIN_ELIGIBILITY",\n            "read_only":True,"host_mutations":0,"provider_requests":0,"cap":256,\n            "cut_at":cut.isoformat(),"plan_state":"NO_VERIFICADO"}\n    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.15)) as db:\n        db.row_factory=sqlite3.Row\n        db.execute("PRAGMA query_only=ON")\n        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,131072)\n        db.set_progress_handler(progress,1000)\n        try:\n            db.execute("BEGIN")\n            def safe_state():\n                row=db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()\n                return row is not None and tuple(row)==("PRODUCTION_PAPER",0) and type(row[1]) is int\n            if not safe_state():\n                result["reason"]="PAPER_ZERO_UNVERIFIED";return result\n            opened=db.execute("SELECT paper_id,source,asset_class FROM paper_positions WHERE status=\'OPEN\' ORDER BY rowid LIMIT 2").fetchall()\n            if len(opened)!=1:\n                result["reason"]="NOT_SINGLE_OPEN_SPOT";result["open_spot_lower_bound"]=len(opened);return result\n            target=opened[0];pid=target["paper_id"]\n            if target["source"]!="PRODUCTION_PAPER" or target["asset_class"]!="OBLIGACIONES" or not isinstance(pid,str) or not 0<len(pid)<=128:\n                result["reason"]="EXACT_ON_PAPER_UNVERIFIED";return result\n            result.update(target_sha256=hashlib.sha256(pid.encode()).hexdigest(),family="OBLIGACIONES",paper_zero_verified=True)\n            present={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type=\'table\' AND name IN ("+",".join("?" for _ in relations)+")",tuple(relations.values()))}\n            counts={key:"NO_VERIFICADO" for key in relations}\n            for key,table in relations.items():\n                if expired():\n                    result["reason"]="READ_BUDGET_EXPIRED";return result\n                if table not in present:continue\n                rows=db.execute("SELECT 1 FROM "+table+" WHERE paper_id=? LIMIT 257",(pid,)).fetchall()\n                counts[key]=len(rows) if len(rows)<=256 else "BOUND_EXCEEDED"\n            result["counts"]=counts\n            def aggregate(table,field,whitelist):\n                if table not in present:return "NO_VERIFICADO"\n                selected=db.execute("SELECT "+field+" FROM "+table+" WHERE paper_id=? LIMIT 257",(pid,)).fetchall()\n                if len(selected)>256:return "BOUND_EXCEEDED"\n                return dict(Counter(r[0] if isinstance(r[0],str) and r[0] in whitelist else "NO_VERIFICADO" for r in selected))\n            result["economic_event_kinds"]=aggregate("paper_fi_economic_events","kind",{"COUPON","AMORTIZATION","FIXING","MARKET_SALE"})\n            result["cash_entry_kinds"]=aggregate("paper_fi_cash_entries","kind",{"COUPON","AMORTIZATION","MARKET_SALE"})\n            result["fill_sides"]=aggregate("paper_fills","side",{"BUY_SIMULATED","SELL_SIMULATED"})\n            result["witness_states"]=aggregate("paper_fi_sale_witness_handoff","state",{"PENDING","WITNESSED","REPLAN"})\n            result["exit_states"]=aggregate("paper_exit_intents","state",{"EXIT_PENDING_MARKET_CLOSED","EXIT_PENDING_EXECUTION","EXIT_PENDING_NO_LIQUIDITY"})\n            result["exit_causes"]=aggregate("paper_exit_intents","cause",{"EOD_PAPER","STOP_PAPER","TAKE_PROFIT_PAPER","MAX_HOLD_PAPER","SCALPING_MAX_HOLD_PAPER","OVERNIGHT_CARRY_EXIT","DAILY_RISK_HARD_STOP","DAILY_RISK_SOFT_STOP","EXPIRY"})\n            if counts["learning"]!="NO_VERIFICADO" and counts["learning"]!="BOUND_EXCEEDED":\n                label=db.execute("SELECT 1 FROM paper_learning_samples WHERE paper_id=? AND label_timestamp IS NOT NULL LIMIT 257",(pid,)).fetchall()\n                result["labelled_learning_count"]=len(label) if len(label)<=256 else "BOUND_EXCEEDED"\n            else:result["labelled_learning_count"]="NO_VERIFICADO"\n            # Candidate planner uses the same installed DB read-only; never its writer.\n            # Abort unknown relations/caps before invoking a planner that can load rows.\n            if any(not isinstance(counts[k],int) for k in ("seed","economic_event","cash_entry","native_sale","spot_sale","receivable","fill","learning","witness","exit_intent","exit_trigger","old_admin_receipt")):\n                result["plan_reason"]="SUPPORT_SCHEMA_OR_CAP_UNVERIFIED"\n            elif planner is not None and not expired():\n                try:\n                    plan=planner(db,pid,cut)\n                    digest=plan.get("plan_sha256")\n                    if plan.get("paper_id")!=pid or not isinstance(digest,str) or not re.fullmatch(r"[0-9a-f]{64}",digest):\n                        raise ValueError("PLAN_DIGEST_INVALID")\n                    result.update(plan_state="ELIGIBLE",plan_sha256=digest)\n                except (ValueError,TypeError,KeyError,ArithmeticError,AttributeError) as exc:\n                    result["plan_state"]="INELIGIBLE_OR_UNVERIFIED"\n                    result["plan_reason"]=str(exc) if str(exc) in frozenset((\'FI_ADMIN_CANCEL_ACTIVE_SALE_WITNESS\', \'FI_ADMIN_CANCEL_ALREADY_CANCELLED\', \'FI_ADMIN_CANCEL_AUDIT_EVENT_MISMATCH\', \'FI_ADMIN_CANCEL_AUTHORITY_FIELDS\', \'FI_ADMIN_CANCEL_AUTHORITY_ID\', \'FI_ADMIN_CANCEL_AUTHORITY_SHA\', \'FI_ADMIN_CANCEL_AUTHORITY_TARGET\', \'FI_ADMIN_CANCEL_ECONOMIC_HISTORY_PAPER_FI_CASH_ENTRIES\', \'FI_ADMIN_CANCEL_ECONOMIC_HISTORY_PAPER_FI_ECONOMIC_EVENTS\', \'FI_ADMIN_CANCEL_ECONOMIC_HISTORY_PAPER_FI_NATIVE_MATURITIES\', \'FI_ADMIN_CANCEL_ECONOMIC_HISTORY_PAPER_FI_NATIVE_SALES\', \'FI_ADMIN_CANCEL_ECONOMIC_HISTORY_PAPER_SALE_RECEIVABLES\', \'FI_ADMIN_CANCEL_ECONOMIC_HISTORY_PAPER_SPOT_SALES\', \'FI_ADMIN_CANCEL_EXACT_NATIVE_ON_REQUIRED\', \'FI_ADMIN_CANCEL_EXIT_CLOCK_ORDER\', \'FI_ADMIN_CANCEL_EXPECTED_PLAN_CHANGED\', \'FI_ADMIN_CANCEL_GENERIC_RECEIPT_OR_ROOT_MISMATCH\', \'FI_ADMIN_CANCEL_IMMUTABLE_SEED_MISMATCH\', \'FI_ADMIN_CANCEL_INTENT_CHANGED\', \'FI_ADMIN_CANCEL_LABEL_OR_OUTCOME_PRESENT\', \'FI_ADMIN_CANCEL_LATCHED_EXIT_REQUIRED\', \'FI_ADMIN_CANCEL_PAPER_SAFETY_REQUIRED\', \'FI_ADMIN_CANCEL_PLAN_CHANGED\', \'FI_ADMIN_CANCEL_RECEIPT_DIGEST\', \'FI_ADMIN_CANCEL_RECEIPT_FIELDS\', \'FI_ADMIN_CANCEL_RECEIPT_MISSING\', \'FI_ADMIN_CANCEL_REPLAY_CONFLICT\', \'FI_ADMIN_CANCEL_ROOT_ALREADY_TERMINAL\', \'FI_ADMIN_CANCEL_ROOT_CHANGED\', \'FI_ADMIN_CANCEL_TERMINAL_ECONOMICS\', \'FI_ADMIN_CANCEL_TERMINAL_INTENT_MISMATCH\', \'FI_ADMIN_CANCEL_TRANSACTION_REQUIRED\', \'FI_ADMIN_CANCEL_TRIGGER_CLOCK_OR_CAUSE\', \'FI_ADMIN_CANCEL_UNTOUCHED_BUY_REQUIRED\')) else "CANDIDATE_PLAN_REJECTED"\n            else:result["plan_reason"]="CANDIDATE_PLAN_NOT_LOADED"\n            if expired() or not safe_state() or db.total_changes:\n                result["reason"]="POSTCHECK_OR_BUDGET_UNVERIFIED"\n                result["plan_state"]="NO_VERIFICADO";result.pop("plan_sha256",None)\n                return result\n            result["state"]="OBSERVED"\n            return result\n        except (sqlite3.Error,ValueError,TypeError,KeyError,OSError):\n            return {"state":"NO_VERIFICADO","scope":result["scope"],"reason":"SQLITE_OR_PLAN_BUDGET_UNVERIFIED","host_mutations":0,"read_only":True}\n        finally:\n            db.set_progress_handler(None,0)\n            db.rollback()\n\nCANDIDATE_FI_SOURCE = {\'rc6_fixed_income_admin_cancel\': (\'c03baac3953e90976ec92d8cae031d4e3d05ff156f2106578fa31790a8a5f8aa\', \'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\')}\ndef exact_candidate_fi_plan(path,cut):\n    # In-memory source only, pinned bytes; never write/import a candidate file on host.\n    import base64,hashlib,types,sys,zlib\n    prior={}\n    try:\n        for name,(expected,encoded) in CANDIDATE_FI_SOURCE.items():\n            if not 0<len(encoded)<100000:raise ValueError("SOURCE_BOUND")\n            inflater=zlib.decompressobj(16+zlib.MAX_WBITS)\n            raw=inflater.decompress(base64.b64decode(encoded,validate=True),75000)\n            if not 0<len(raw)<75000 or not inflater.eof or inflater.unconsumed_tail or inflater.unused_data or hashlib.sha256(raw).hexdigest()!=expected:\n                raise ValueError("SOURCE_PIN_MISMATCH")\n            prior[name]=sys.modules.get(name)\n            mod=types.ModuleType(name)\n            sys.modules[name]=mod\n            exec(compile(raw,name+".py","exec"),mod.__dict__)\n        result=bounded_fi_admin_probe(path,cut,sys.modules["rc6_fixed_income_admin_cancel"].plan_open_fi_admin_cancel)\n        result["planner_sources"]={k:v[0] for k,v in CANDIDATE_FI_SOURCE.items()}\n        return result\n    finally:\n        for name,old in reversed(tuple(prior.items())):\n            if old is None:sys.modules.pop(name,None)\n            else:sys.modules[name]=old\ntry:\n    out["fi_admin_probe"]=exact_candidate_fi_plan(database_path(),datetime.now(timezone.utc))\nexcept (ValueError,TypeError,KeyError,AttributeError,ImportError,OSError,ArithmeticError,SyntaxError):\n    out["fi_admin_probe"]={"state":"NO_VERIFICADO","reason":"PINNED_CANDIDATE_PLAN_UNVERIFIED"}\n\nprint(json.dumps(out,allow_nan=False))\n'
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
             '--since=2026-12-21 13:00:00 UTC','--lines=3000']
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


def host():
    """This function runs streamed under rootless host identity; no host write."""
    import os, pwd, sys
    from datetime import datetime,timezone
    from zoneinfo import ZoneInfo
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    u=pwd.getpwuid(os.getuid())
    if u.pw_name!="porotaadmin" or os.getuid()!=os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source=Path(u.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if not source.is_dir() or any(p.is_symlink() for p in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE,Identity,database_snapshot,read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host
    user=Identity.current()
    with scheduler_lock(user):
        state,_=read_release_state(user)
        assert (state["deployment_sha"],state["source_sha"],state["source_tree"],state["image_id"],state["health"]["orders_guard"]) == (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED")
        assert (state["operating_mode"],state["execution_mode"],state["shadow_isolated"],state["real_orders_sent"])==("PRODUCTION_PAPER","SIMULATION",True,0)
    manager,verified,_=verified_host(ROOT,user)
    assert state==verified
    roles={}
    pids={}
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE
        pids[role]=ctr["State"].get("Pid")
        roles[role]={"running":True,"health":ctr["State"].get("Health",{}).get("Status"),"restart_count":ctr.get("RestartCount"),"oom_killed":ctr["State"].get("OOMKilled")}
    # Verify the exact host database identity before sampling. Never open a writable DB.
    dbpath=ROOT/DB_RELATIVE
    assert database_snapshot(dbpath)==state["database"]
    ctr=manager.check_role(state,"observer")
    # Start and end resource samples bracket exactly the existing lock census.
    # A failed optional metric is typed unknown, never fabricated or an
    # excuse to omit the lock sample or real-order counter check.
    before=_read_best(lambda:resource_snapshot(dbpath,pids))
    locks=lock_census(dbpath.with_name(dbpath.name+"-shm"),ctr["State"].get("Pid"))
    after_pids={role:manager.check_role(state,role)["State"].get("Pid") for role in pids}
    after=_read_best(lambda:resource_snapshot(dbpath,after_pids))
    resources=(_read_best(lambda:resource_delta(before,after)) if before and after and pids==after_pids else None)
    if resources is None:resources={"status":"NO_VERIFICADO","reason":"RESOURCE_SNAPSHOT_OR_ROLE_PID_UNVERIFIED"}
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",OBSERVER,SOURCE,TREE,INSTALLED,MODE,timeout=15)
    if result.returncode: raise ValueError("OBSERVER_READ_UNVERIFIED")
    output=json.loads(result.stdout)
    assert output["source_sha"]==SOURCE and output["source_tree"]==TREE and output["real_orders_sent"]==0 and output["query_only"] is True and output["phase"]==MODE
    output["scheduler"] = _read_best(bounded_cadence) or {"state":"NO_VERIFICADO"}
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    output.update(status="OBSERVED",deployment_sha=PRODUCT,image_id=IMAGE,host_mutations=0,provider_requests=0,read_only=True,roles=roles,lock_census=locks,resources=resources,days=[{"session_date_art":datetime.now(ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat()}])
    return output

def compare_baseline(result,expected=BASELINE,phase="postdeploy"):
    if result.get("status")!="OBSERVED" or result.get("real_orders_sent")!=0:return False
    days=result.get("days",[])
    if len(days)!=3 or set(d.get("session_date_art") for d in days)!=set(expected):return False
    checks=[]
    for d in days:
        key=d["session_date_art"];data=d["ledger"]
        same=data.get("status")=="OBSERVED" and data.get("census")==expected[key]
        d["baseline_match"]=same
        checks.append(same and all(d.get(k,{}).get("status")=="OBSERVED" for k in ("causal_buy_gate","family_scanner_rca","independent_family_rca")))
    result["baseline"]={"run_id":BASELINE_RUN,"artifact_id":BASELINE_ARTIFACT,"zip_sha256":BASELINE_ZIP_SHA256,
         "expected":expected,"all_ledger_days_match":all(d["baseline_match"] for d in days),"scope":"UNCHANGED_HISTORICAL_LEDGER_NOT_NEW_HISTORICAL_TRADES"}
    expected_cap_status="OBSERVED" if phase=="postdeploy" else "NOT_REQUESTED_BASELINE_DIAGNOSTIC"
    return all(checks) and result.get("phase")==phase and result.get("installed_cap_guard",{}).get("status")==expected_cap_status and result.get("fci_current_accounting",{}).get("status")=="OBSERVED"

def main():
    import os,sys
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--phase",choices=("baseline_diagnostic","postdeploy"),required=True)
    for field in ("deployment-sha","source-sha","source-tree","image-id","attempt"):
        parser.add_argument("--"+field,required=True)
    args=parser.parse_args()
    source_root=Path("installed-code").resolve()
    sys.path.insert(0,str(source_root))
    from scripts.porota_actions_host import connection,ssh_run
    receipt=json.loads(args.receipt.read_bytes())
    expected={k:getattr(args,k) for k in ("deployment_sha","source_sha","source_tree","image_id","attempt")}
    assert all(re.fullmatch("[a-f0-9]{40}",expected[k]) for k in ("deployment_sha","source_sha","source_tree"))
    assert re.fullmatch("sha256:[a-f0-9]{64}",expected["image_id"]) and re.fullmatch("[0-9]+-[0-9]+",expected["attempt"])
    physical=receipt["deployment_phases"]["physical_installation"]
    installed=datetime.fromisoformat(physical["containers_started_at"]).astimezone(timezone.utc).isoformat()
    assert physical["state"]=="DESPLEGADO" and receipt["health"]["orders_guard"]=="BLOCKED"
    assert all(receipt[k]==v for k,v in expected.items()) and receipt["real_orders_sent"]==0
    assert receipt["operating_mode"]=="PRODUCTION_PAPER" and receipt["execution_mode"]=="SIMULATION" and receipt["shadow_isolated"] is True
    text=Path(__file__).read_text().split("def main():",1)[0]
    for label,key in (("PRODUCT","deployment_sha"),("SOURCE","source_sha"),("TREE","source_tree"),("IMAGE","image_id")):
        text+=f"\n{label}={expected[key]!r}\n"
    text+=f"\nINSTALLED={installed!r}\nMODE={args.phase!r}\n"
    text+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(e).__name__}))\n"
    result={"status":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=text.encode(),timeout=115)
        if not received.returncode and len(received.stdout)<=4*1024*1024:
            result=json.loads(received.stdout)
    except (ValueError,OSError):pass
    matches=result.get("status")=="OBSERVED" and result.get("real_orders_sent")==0 and len(result.get("days",[]))==1
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("READ_ONLY",result.get("status"),"LIVE_WHEEL_RECEIPT",matches,"real_orders_sent",result.get("real_orders_sent"))
    for d in result.get("days",[]):print("DAY",d["session_date_art"],"baseline_match",d.get("baseline_match"),"causal",d.get("causal_buy_gate",{}).get("status"))
    latest=result.get("caucion_latest_per_tenor",{}).get("status")
    print("CAUCION_LATEST_CACHE",latest)
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())



