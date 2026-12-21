"""Postdeploy exact historical fill/position reconciliation + installed cap check (READ_ONLY)."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
BASELINE_ZIP_SHA256="791db26dd438beecf593ad52692eb09699148b1ef976f4dd0f9c053f47fd5fda"
BASELINE_RUN=50706805711
BASELINE_ARTIFACT=17398543403
BASELINE={'2026-12-16': {'closed': 39, 'fees': '1430.74', 'fills': 78, 'fills_digest': '8ca0efb309900b8e6d9e2ebc5ed634db9424b16e6f14f0323ef03dd9573563a7', 'net': '-2380.602940', 'positions': 39, 'positions_digest': '1a1c1e667417eb6b04c03ca4339b8e27d713158e1a7e8a7fd711346c702cc79f', 'summary_digest': 'e6a9a16005f09ae0a8a6cccbd756e7575e9c8aa50429e8dd4981793c834fe0ee', 'wins': 1}, '2026-12-17': {'closed': 44, 'fees': '1488.81', 'fills': 91, 'fills_digest': '4e4c8f4f00f7e12900ab22aa40b8c9d0af470c07b6ccc4b6f9247e6529704c7c', 'net': '-1144.487060', 'positions': 44, 'positions_digest': '8b3fa56c523831d77ca6d61ea59b64ce6489c42f134926b357100d83cf93bdbc', 'summary_digest': '05f590673543542b5f3365262bfe3f4e5f1d550856557fe91a4b0c341e090760', 'wins': 1}, '2026-12-18': {'closed': 46, 'fees': '1418.09', 'fills': 95, 'fills_digest': '83e04fa8835b6ecbbf62478d6ff8654c215f50b8670e9ad304f323d85f704239', 'net': '-394.669010', 'positions': 46, 'positions_digest': '04238345fc852771f1a5092750f7806f9e0beaa20410c9e4254e914c0b8aa34e', 'summary_digest': '9dadb8b43145eede2b20e422978c9cf9248171c03da6894e1b371465a8aa5fb4', 'wins': 1}}
OBSERVER = r'''
from collections import Counter,defaultdict
from datetime import date,datetime,time,timedelta,timezone
from decimal import Decimal
import hashlib,json,os,re,sqlite3,stat,sys,time as clock
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from cg_paper_workspace import database_path
if not __debug__:raise RuntimeError("ASSERTIONS_DISABLED")
def tag(v):
    if v is None:return None
    return v if isinstance(v,str) and re.fullmatch(r'[A-Z0-9_./+$()&%-]{1,96}',v) else "UNCLASSIFIED"
def iso(v):
    if not v:return None
    t=datetime.fromisoformat(v)
    assert t.tzinfo is not None
    return t.astimezone(timezone.utc).isoformat()
def num(v):
    if v is None:return None
    n=Decimal(str(v))
    assert n.is_finite() and len(str(n))<=64 and abs(n.adjusted())<=32
    return str(n)
def ident(v):return hashlib.sha256(str(v).encode()).hexdigest()[:24]
def canonical(v):return json.dumps(v,ensure_ascii=True,sort_keys=True,separators=(",",":"),allow_nan=False)
def digest(rows):return hashlib.sha256(canonical(sorted(rows,key=canonical)).encode()).hexdigest()
def limited(rows,limit):
    result=list(rows)
    assert len(result)<=limit
    return result
def sha(v):return v if isinstance(v,str) and re.fullmatch("[a-f0-9]{40}",v) else None
def project(column,paths):
    return ",".join("CASE WHEN length("+column+")<=65536 AND json_valid("+column+") THEN json_extract("+column+",'"+p+"') END" for p in paths)
# Audit-only: two partial indexes cover declared PAPER actions without
# forcing SQLite to walk the wide historical paper_decisions table.
DECISION_CAP=15000
DECISION_VM_BUDGET=2_000_000
DECISION_FAMILIES=frozenset(("ACCIONES","CEDEARS","ETFS","BONOS","LETRAS","OBLIGACIONES","OPCIONES","FUTUROS","CAUCIONES","FCI"))
DECISION_REASON_LITERALS=frozenset(('A3_ARGENTINA_CLEARING_OFFICIAL', 'A3_VISOR_BOUNDED_TRADE_WINDOW_V1', 'A3_VISOR_FEED_OR_QUOTE_ABSENT', 'A3_VISOR_MINIMUM_EVENT_SPACING_V1', 'A3_VISOR_PROFILE_REQUIRED', 'A3_VISOR_SEQUENCED', 'BASELINE_SCORE_THRESHOLD', 'BASELINE_UNAVAILABLE', 'BOOK_DEPTH', 'BOOK_DEPTH_BEFORE_ENTRY', 'BOOK_DEPTH_INVALID', 'BOOK_MARK', 'BOOK_STALE', 'BOOK_TIME_FUTURE', 'BOOK_TIME_MISSING', 'BOOK_UNAVAILABLE', 'CLOCK_REGRESSION', 'CLOCK_ROLLBACK', 'CLOCK_UNVERIFIED', 'CONCURRENT_RISK_BASELINE_UNAVAILABLE', 'CONCURRENT_RISK_BUDGET_EXHAUSTED', 'CONCURRENT_RISK_NOT_CONFIGURED', 'CONCURRENT_RISK_PROJECTION_CHANGED', 'CONTRACT_EXECUTION_GRID', 'CONTRACT_IDENTITY', 'CONTRACT_IDENTITY_INVALID', 'CONTRACT_NOT_SIMULATABLE', 'CONTRACT_QUOTE_PRICE', 'DAILY_RISK_', 'DAILY_RISK_BASELINE_UNAVAILABLE', 'DAILY_RISK_PROJECTED_LOSS', 'DAILY_RISK_PROJECTED_SOFT_STOP', 'DAILY_RISK_SOFT_STOP', 'DAILY_RISK_STALE_MARKS', 'DAILY_RISK_UNKNOWN_CURRENCY', 'DAILY_RISK_UNKNOWN_FAMILY', 'ECONOMICS_BINDING_NET_REWARD_RISK_INSUFFICIENT', 'ECONOMICS_BINDING_RANGE_BELOW_COST', 'ECONOMICS_CONTRACT_UNAVAILABLE', 'ECONOMICS_MODEL_GATE', 'EOD_PAPER', 'EOD_POLICY_UNAVAILABLE', 'EXIT_', 'EXIT_ADMISSION_TRANSACTION_REQUIRED', 'EXIT_DUE', 'EXIT_HANDLED', 'EXIT_PARTIAL', 'EXIT_PENDING_', 'EXIT_PENDING_COST_CONTRACT', 'EXIT_PENDING_EXECUTION', 'EXIT_PENDING_FI_NATIVE_EVIDENCE', 'EXIT_PENDING_IDENTITY_MISMATCH', 'EXIT_PENDING_NO_LIQUIDITY', 'EXIT_READER_COVERAGE_EXPIRED', 'EXIT_READER_COVERAGE_UNVERIFIED', 'EXIT_READER_GATEWAY_CHANGED', 'EXIT_READER_PORTFOLIO_CHANGED', 'EXIT_UNVERIFIED', 'FI_', 'FI_BASELINE_UNPRICED', 'FI_BOND_DOWNSIDE_BUDGET_RED', 'FI_BOND_DURATION_OR_COUPON_EVIDENCE_RED', 'FI_BONO_PAPER_V1', 'FI_EVIDENCE_CLOCK_INVALID', 'FI_EVIDENCE_CONTRACT_ECONOMICS_MISMATCH', 'FI_EVIDENCE_DIGEST_INVALID', 'FI_EVIDENCE_DIRECTORY_UNAVAILABLE', 'FI_EVIDENCE_DUPLICATE_JSON_KEY', 'FI_EVIDENCE_EXACT_CONTRACT_REQUIRED', 'FI_EVIDENCE_EXACT_IDENTITY_MISSING', 'FI_EVIDENCE_EXIT_HORIZON_INVALID', 'FI_EVIDENCE_FAMILY_UNSUPPORTED', 'FI_EVIDENCE_FILE_PROOF_INVALID', 'FI_EVIDENCE_FILE_UNAVAILABLE', 'FI_EVIDENCE_FLOW_OBLIGATION_DUPLICATE', 'FI_EVIDENCE_FLOW_PROVENANCE_MISMATCH', 'FI_EVIDENCE_FLOW_SET_INVALID', 'FI_EVIDENCE_GATED_PAPER_V1', 'FI_EVIDENCE_HASH_MISMATCH', 'FI_EVIDENCE_IDENTITY_AMBIGUOUS', 'FI_EVIDENCE_INDEPENDENT_DOCUMENTS_REQUIRED', 'FI_EVIDENCE_INPUT_INVALID', 'FI_EVIDENCE_JSON_INVALID', 'FI_EVIDENCE_MANIFEST_IDENTITY_INVALID', 'FI_EVIDENCE_MANIFEST_RECEIPTS_INVALID', 'FI_EVIDENCE_NATIVE_PPI_PROVENANCE_REQUIRED', 'FI_EVIDENCE_NATIVE_QUOTE_CLOCK_INVALID', 'FI_EVIDENCE_NONFINITE_JSON', 'FI_EVIDENCE_NOT_YET_KNOWN_OR_EXPIRED', 'FI_EVIDENCE_NO_FLOWS_IN_HOLDING_HORIZON', 'FI_EVIDENCE_OBJECT_REQUIRED', 'FI_EVIDENCE_PATH_INVALID', 'FI_EVIDENCE_RECEIPT_IDENTITY_MISMATCH', 'FI_EVIDENCE_REFERENCED_DOCUMENT_MISMATCH', 'FI_EVIDENCE_RELEASE_ATTESTATION_INVALID', 'FI_EVIDENCE_RELEASE_PIN_MISSING', 'FI_EVIDENCE_REVIEW_CLOCK_INVALID', 'FI_EVIDENCE_SIZE_OR_TYPE_INVALID', 'FI_EVIDENCE_SOURCE_OR_OOS_ATTESTATION_INVALID', 'FI_EXIT', 'FI_EXIT_HORIZON_INVALID', 'FI_EXIT_MATURITY_BEFORE_BUY', 'FI_EXIT_MODE_UNSUPPORTED', 'FI_EXIT_NATIVE_LOT_INVALID', 'FI_EXIT_POSITION_MISSING', 'FI_EXIT_REDEMPTION_PLAN_REVIEW_MISMATCH', 'FI_FAMILY_UNSUPPORTED', 'FI_INPUT_PRODUCER_FAILED_CLOSED', 'FI_INPUT_PRODUCER_INCOMPLETE', 'FI_INPUT_PRODUCER_UNAVAILABLE', 'FI_IOL_BOOK_UNVERIFIED', 'FI_IOL_ECONOMICS_DIRECTORY_UNAVAILABLE', 'FI_IOL_ENTRY_BOOK_OR_TRADE_STALE', 'FI_IOL_ENTRY_TRADE_GENERATION_UNVERIFIED', 'FI_IOL_ENTRY_TRADE_PROOF_MISMATCH', 'FI_IOL_ENTRY_WRONG_MARKET_SESSION', 'FI_IOL_EXACT_NOMINAL_CONTRACT_REQUIRED', 'FI_IOL_EXACT_VARIANT_UNSUPPORTED', 'FI_IOL_FAMILY_UNSUPPORTED', 'FI_IOL_GATEWAY_BOOK_ASSET_MISMATCH', 'FI_IOL_GATEWAY_BOOK_CAPTURE_CLOCK_UNVERIFIED', 'FI_IOL_GATEWAY_BOOK_CROSSED', 'FI_IOL_GATEWAY_BOOK_DEPTH_OR_CLOCK_UNVERIFIED', 'FI_IOL_GATEWAY_BOOK_OVERSIZE', 'FI_IOL_GATEWAY_BOOK_RECEIPT_UNVERIFIED', 'FI_IOL_GATEWAY_BOOK_STALE', 'FI_IOL_HELD_BOOK_UNVERIFIED', 'FI_IOL_HELD_NOMINAL_CONTRACT_MISMATCH', 'FI_IOL_MARKET_POLICY_CHANGED_BEFORE_ADMISSION', 'FI_IOL_MARKET_POLICY_EXACT_IDENTITY_UNVERIFIED', 'FI_IOL_MARKET_POLICY_REVIEW_CLOCK_INVALID', 'FI_IOL_MARKET_POLICY_UNVERIFIED', 'FI_IOL_NATIVE_NOMINAL_UNITS_INVALID', 'FI_IOL_NOMINAL_QUANTITY_GRID_UNVERIFIED', 'FI_IOL_PRICE_OR_DEPTH_CONTRACT_CONFLICT', 'FI_IOL_PRICE_OR_DEPTH_UNITS_UNVERIFIED', 'FI_IOL_QUOTE_BOOK_MISMATCH', 'FI_LETRA_PAPER_V1', 'FI_LETTER_FIXED_DISCOUNT_REDEMPTION_RED', 'FI_MARKET', 'FI_MARKET_SALE_BOOK2_TRUST_UNBOUND', 'FI_MARKET_SALE_PAPER_COST_UNVERIFIED', 'FI_MATURITY_OFFICIAL_EVENT_RECEIPT_PENDING', 'FI_MODEL', 'FI_MODEL_CHANGED_BEFORE_ADMISSION', 'FI_MODEL_EXACT_NOMINAL_VARIANT_REQUIRED', 'FI_MODEL_HORIZON_CHANGED_BEFORE_ADMISSION', 'FI_MODEL_INPUTS_INVALID', 'FI_MODEL_INPUTS_UNAVAILABLE', 'FI_MODEL_NOMINAL_CONTRACT_CONFLICT', 'FI_MODEL_PAPER_COST_UNVERIFIED', 'FI_MODEL_PROPOSAL_BELOW_MINIMUM', 'FI_MODEL_PROPOSAL_BROKER_UNVERIFIED', 'FI_MODEL_PROPOSAL_INPUT_INVALID', 'FI_MODEL_PROPOSAL_POLICY_UNVERIFIED', 'FI_MODEL_REFERENCE_INVALID', 'FI_MODEL_REFERENCE_OVERSIZE', 'FI_MODEL_REFERENCE_UNAVAILABLE', 'FI_MODEL_TERMS_CHANGED_BEFORE_ADMISSION', 'FI_NATIVE_EVENT_EXIT_ENGINE_NOT_BOUND', 'FI_NATIVE_EVIDENCE', 'FI_NATIVE_EVIDENCE_REQUIRED', 'FI_NATIVE_EXIT_LIFECYCLE_MISMATCH', 'FI_NATIVE_INTRADAY_', 'FI_NATIVE_INTRADAY_MODEL_CANDIDATE', 'FI_NATIVE_MARKET_ENTRY_BASIS_INVALID', 'FI_NATIVE_MARKET_ENTRY_EXCEEDS_REVIEWED_OUTLAY', 'FI_NATIVE_MARKET_EXIT_PLAN_INVALID', 'FI_NATIVE_MARKET_OPENING_LEDGER_REJECTED', 'FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY', 'FI_NATIVE_MARKET_SALE_PARTIAL', 'FI_NATIVE_MATURITY_ENTITLEMENT_UNVERIFIED', 'FI_NATIVE_MATURITY_ENTRY_BASIS_INVALID', 'FI_NATIVE_MATURITY_EVENT_LEDGER_V1', 'FI_NATIVE_MATURITY_LIFECYCLE_MISSING', 'FI_NATIVE_MATURITY_OPENING_LEDGER_REJECTED', 'FI_NATIVE_MATURITY_PLAN_INVALID', 'FI_NATIVE_MATURITY_REVIEWED', 'FI_NATIVE_MATURITY_REVIEWED_LOT_EXCEEDS_CAPACITY', 'FI_NATIVE_PAPER_MARKET_SALE', 'FI_NATIVE_SALE_ATOMIC_RECONCILIATION_FAILED', 'FI_NATIVE_SALE_BOOKING_CLOCK_ROLLBACK', 'FI_NATIVE_SALE_CALLER_QUOTE_MISMATCH', 'FI_NATIVE_SALE_CALLER_TERMS_MISMATCH', 'FI_NATIVE_SALE_ECONOMIC_RECONCILIATION_FAILED', 'FI_NATIVE_SALE_EVIDENCE_BYTES_REQUIRED', 'FI_NATIVE_SALE_EVIDENCE_NOT_CANONICAL', 'FI_NATIVE_SALE_EVIDENCE_PIN_MISMATCH', 'FI_NATIVE_SALE_EXACT_IOL_BOOK_PIT_REQUIRED', 'FI_NATIVE_SALE_EXACT_PPI_BOOK_PIT_REQUIRED', 'FI_NATIVE_SALE_EXCEEDS_OWNED_RESIDUAL_VN', 'FI_NATIVE_SALE_EXECUTION_PRICE_INVALID', 'FI_NATIVE_SALE_FEE_MODEL_RECEIPT_MISMATCH', 'FI_NATIVE_SALE_IMMUTABLE_VN_MISSING', 'FI_NATIVE_SALE_INSUFFICIENT_EXECUTABLE_DEPTH', 'FI_NATIVE_SALE_JOURNAL_OR_DEPTH_CONFLICT', 'FI_NATIVE_SALE_LOCKED_POLICY_CHANGED', 'FI_NATIVE_SALE_LOCKED_WRITER_ACK_MISMATCH', 'FI_NATIVE_SALE_OPEN_LEDGER_MISMATCH', 'FI_NATIVE_SALE_OPEN_LOT_REQUIRED', 'FI_NATIVE_SALE_ORPHAN_POSITION', 'FI_NATIVE_SALE_PAPER_SESSION_NOT_OPEN', 'FI_NATIVE_SALE_PAPER_ZERO_ORDERS_REQUIRED', 'FI_NATIVE_SALE_POSITION_OR_RECEIPT_INVALID', 'FI_NATIVE_SALE_QUOTE_CONTRACT_IDENTITY_CONFLICT', 'FI_NATIVE_SALE_REMAINDER_AWAITS_ISSUER_REVIEW', 'FI_NATIVE_SALE_REPLAY_CLOCK_ROLLBACK', 'FI_NATIVE_SALE_REPLAY_CONFLICT', 'FI_NATIVE_SALE_REQUEST_INVALID', 'FI_NATIVE_SALE_SCHEMA_MISSING', 'FI_NATIVE_SALE_SEED_DRIFT', 'FI_NATIVE_SALE_SETTLEMENT_CALENDAR_UNVERIFIED', 'FI_NATIVE_SALE_SIGNED_POLICY_MISMATCH', 'FI_NATIVE_SALE_SIGNED_REQUEST_MISMATCH', 'FI_NATIVE_SALE_SIGNED_VN_EXCEEDED', 'FI_NATIVE_SALE_SLIPPAGE_POLICY_INVALID', 'FI_NATIVE_SALE_STEP_OR_SHARED_BOOK_DEPTH_EXCEEDED', 'FI_NATIVE_SALE_TERMINAL_HAS_RESIDUAL_VN', 'FI_NATIVE_SALE_TERMINAL_LEDGER_MISMATCH', 'FI_NATIVE_SALE_TERMINAL_WRITE_CONFLICT', 'FI_NATIVE_SIGNAL_CHANGED_BEFORE_ADMISSION', 'FI_NATIVE_SIGNED_BOOK2_PENDING', 'FI_NATIVE_STRATEGY_NOT_BOUND', 'FI_NET_EDGE_AFTER_FEES_TOO_LOW', 'FI_NOMINAL_CONTRACT_UNVERIFIED', 'FI_OFFICIAL_TERMS_UNVERIFIED', 'FI_ON_CREDIT_OR_CARRY_EVIDENCE_RED', 'FI_ON_DOWNSIDE_BUDGET_RED', 'FI_ON_PAPER_V1', 'FI_OOS_EDGE_OR_DRAWDOWN_RED', 'FI_OOS_INDEPENDENT_PROOF_MISSING', 'FI_OOS_SAMPLE_INSUFFICIENT', 'FI_OOS_TEMPORAL_LEAKAGE', 'FI_PAPER_CANDIDATE_VALIDATED', 'FI_PAPER_INPUTS_UNAVAILABLE', 'FI_PAPER_MARKET_SALE_MODELED_SETTLEMENT', 'FI_PAPER_NO_SELL_TERMINAL_RECEIPT_VERIFIED', 'FI_PIT_SCENARIO_MISSING', 'FI_PNL_UNPRICED', 'FI_RISK_SCENARIO_UNVERIFIED', 'FI_SCENARIO_CLOCK_MISMATCH', 'FI_SCENARIO_NOT_INDEPENDENT_ENTRY_PROOF', 'FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED', 'FI_SHADOW_LOT_MISMATCH', 'FI_SHADOW_NATIVE_QUOTE_ONLY', 'FI_SIGNAL', 'FI_SOURCE_ATTESTATION_MISSING', 'FI_STRATEGY_RESULT_INVALID', 'FI_TERMS_OR_OOS_EVIDENCE_MISSING', 'FI_UNSUPPORTED_PAPER_V1', 'FI_WAIT_REVIEWED_ISSUER_MATURITY', 'FUTURES_ADMISSION', 'FUTURES_AI_BINDING_PATH_NOT_VALIDATED', 'FUTURES_BINDING_LEARNING_POLICY_NOT_VALIDATED', 'FUTURES_BOOK_INVALID', 'FUTURES_CAPACITY', 'FUTURES_CAPITAL_LIQUIDITY_OR_RISK_INSUFFICIENT', 'FUTURES_CONTRACT_REQUIRED', 'FUTURES_DISABLED_BY_SCOPE', 'FUTURES_EOD_NO_NEW_ENTRIES', 'FUTURES_EXACT_COST_MODEL_REQUIRED_FOR_BINDING_ECONOMICS', 'FUTURES_EXACT_PAPER_CONTRACT_REQUIRED', 'FUTURES_FEE_MODEL_INVALID', 'FUTURES_FIXED_COMPONENTS_NOT_EXACT', 'FUTURES_INTEGER_CONTRACT_STEP_REQUIRED', 'FUTURES_LOCKED', 'FUTURES_MARK_EVENT_COLLISION', 'FUTURES_NATIVE_WARMUP_INCOMPLETE', 'FUTURES_PAPER_OPENED_SIMULATED', 'FUTURES_POLICY_AUTHORITY_UNAVAILABLE', 'FUTURES_POSITION_ALREADY_OPEN', 'FUTURES_PPI_PRIMARY_IDENTITY_REQUIRED', 'FUTURES_QUOTE_CONTRACT_IDENTITY_MISMATCH', 'FUTURES_RISK_MODEL_INVALID', 'FUTURES_SCORE_BELOW_VERSIONED_THRESHOLD', 'FUTURES_SESSION_TIME_NAIVE', 'FUTURES_SPECIALIZED_DLR_SIGNAL', 'FUTURES_SPECIALIZED_SIGNAL_REQUIRED', 'FUTURES_SPREAD_TOO_WIDE', 'FUTURES_TOTAL_EXPOSURE_CAP', 'FUTURES_UNDERLYING_CONCENTRATION_CAP', 'INVALID_BOOK', 'INVALID_BOOK_TIMESTAMP', 'INVALID_INTRADAY_TIMESTAMP', 'INVALID_JSON', 'INVALID_LEDGER', 'INVALID_OR_NAIVE_TIMESTAMP', 'INVALID_SCALPING_BOOK', 'INVALID_SCALPING_CANDIDATE_TIMESTAMP', 'IOL_BOOK_TWO_SIDED_UNVERIFIED', 'IOL_CANDLE_QUOTE_MISMATCH', 'IOL_CANDLE_TRADE_SAMPLE_HOLD', 'IOL_CATALOG_IDENTITY_NOT_ELIGIBLE', 'IOL_CATALOG_OBSERVATION_MISMATCH', 'IOL_CATALOG_RECEIPT_HOLD', 'IOL_DECISION_INPUT_INVALID', 'IOL_EXECUTABLE_SOURCE_UNVERIFIED', 'IOL_EXIT_BOOK_PERSISTED', 'IOL_EXIT_BOOK_SCOPE_CHANGED', 'IOL_EXIT_OBSERVATION_ONLY', 'IOL_EXIT_SNAPSHOT_RECEIPT_MISMATCH', 'IOL_EXIT_WRITER_TRANSACTION_ALREADY_OPEN', 'IOL_FRESH_TRADE_SAMPLE_UNAVAILABLE', 'IOL_FUTURES_BOOK_UNVERIFIED', 'IOL_GATEWAY_TRADE_SERIES', 'IOL_INPUT_CLOCK_INVALID', 'IOL_INTERVAL_VOLUME_UNVERIFIED', 'IOL_LAST_TRADE_EVIDENCE_MISMATCH', 'IOL_LAST_TRADE_EVIDENCE_MISSING', 'IOL_LAST_TRADE_EVIDENCE_UNVERIFIED', 'IOL_LIVE_BOOK', 'IOL_MARKET_EVIDENCE_WRONG_SESSION', 'IOL_MCP', 'IOL_MINIMUM_EVENT_SPACING', 'IOL_NEW_REST_CONFIRMATION', 'IOL_OPTION_STREAM_TRANSPORT_UNVERIFIED', 'IOL_QUOTE_CLOCK_INCONSISTENT', 'IOL_RECEIPT_OUTSIDE_DECISION_CUT', 'IOL_REST', 'IOL_REST_TRADE_SAMPLE', 'IOL_SCALPING_', 'IOL_SCALPING_CURRENT_MISMATCH', 'IOL_SCALPING_EVALUATING', 'IOL_SCALPING_GATEWAY_STATUS_UNAVAILABLE', 'IOL_SCALPING_MULTIPLE_PRE_SIGNAL_VETOES', 'IOL_SCALPING_REST_CONFIRMATION_PENDING', 'IOL_SCALPING_REST_TRADE_MISSING', 'IOL_SCALPING_SQLITE_CYCLE_INCOMPLETE', 'IOL_SCALPING_TRADE_ALREADY_EVALUATED', 'IOL_SCALPING_WINDOW_CHANGED', 'IOL_SCALPING_WINDOW_WARMING', 'IOL_SPECIALIZED_ENTRY_EVIDENCE_REQUIRED', 'IOL_WEBSOCKET', 'IOL_WINDOW_CLOCK_INCONSISTENT', 'IOL_WS_NO_FRESH_CANDIDATES', 'IOL_WS_NO_HOT_CANDIDATES', 'IOL_WS_PRIORITY', 'MARKET_ADMISSION', 'MARKET_CLOSED', 'MARKET_CLOSED_OR_CALENDAR_UNKNOWN', 'MARKET_EXIT', 'MARKET_OPEN', 'MARKET_SALE', 'NATIVE_DECISION', 'NATIVE_EOD_HORIZON_UNAVAILABLE', 'NATIVE_EXACT_VECTOR', 'NATIVE_PAPER_SESSION_POLICY', 'NATIVE_QUOTE_ONLY', 'NO_GO_PAPER_SCALPING', 'OPENING_AUTHORITY', 'OPENING_NOT_AUTHORIZED', 'OPTION_', 'OPTION_CONTRACT', 'OPTION_CONTRACT_REQUIRED', 'OPTION_CURRENT_SNAPSHOT_LINK_UNVERIFIED', 'OPTION_CURRENT_SNAPSHOT_UNVERIFIED', 'OPTION_EVIDENCE_GATED_PAPER_V1', 'OPTION_IDENTITY', 'OPTION_IOL_QUOTE_UNVERIFIED', 'OPTION_LONG_UNDERLYING_TREND_PAPER_V1', 'OPTION_NATIVE_SIGNAL_CHANGED_BEFORE_ADMISSION', 'OPTION_NATIVE_STRATEGY_NOT_BOUND', 'OPTION_NATIVE_UNDERLYING_IDENTITY_MISMATCH', 'OPTION_PAPER_INPUTS_UNAVAILABLE', 'OPTION_STRATEGY_QUANTITY', 'OPTION_STRATEGY_QUANTITY_INVALID', 'OPTION_TERMS', 'OPTION_TERMS_REQUIRED', 'OPTION_UNDERLYING_EVIDENCE_MISSING', 'PAPER_ADMISSION_GUARD_MISSING', 'PAPER_ASSUMED_VN', 'PAPER_CONSERVATIVE_CALENDAR', 'PAPER_COST_MODEL_NOT_PPI_ACCOUNT_FEE', 'PAPER_COST_POLICY_CHANGED_BEFORE_ADMISSION', 'PAPER_COST_SCHEDULE_ACCOUNT_UNVERIFIED', 'PAPER_CURRENT_RELEASE_REVALIDATED', 'PAPER_DAILY_GO_ALREADY_CURRENT', 'PAPER_DAILY_LOSS', 'PAPER_DECISION_KEY_ALREADY_COMMITTED', 'PAPER_DECISION_KEY_INVALID', 'PAPER_EMERGENCY_MAX_OPEN_POSITIONS', 'PAPER_EOD_POLICY', 'PAPER_EQUITY_LEDGER_CHANGED', 'PAPER_ESTIMATE_NOT_BROKER_MARGIN', 'PAPER_ESTIMATE_NOT_BROKER_TERMS', 'PAPER_ETF_COST_RECEIPT_INVALID', 'PAPER_ETF_NO_AFFORDABLE_LOT', 'PAPER_ETF_STOP_PRICE_NOT_REPRESENTABLE', 'PAPER_EVENT_COVERAGE_60S_V1', 'PAPER_EXACT_CONTRACT_MISMATCH', 'PAPER_EXACT_CONTRACT_NOT_READY', 'PAPER_EXACT_CONTRACT_UNAVAILABLE', 'PAPER_EXIT_STATE', 'PAPER_FILLED_BUY', 'PAPER_FILLED_SELL', 'PAPER_FI_PROPOSAL_POLICY', 'PAPER_FUTURE_', 'PAPER_FUTURE_CLOSE', 'PAPER_FUTURE_OPEN', 'PAPER_HISTORICAL_CANDLE_SHADOW', 'PAPER_INTRADAY_BATCH_LIMIT', 'PAPER_INTRADAY_FEE_REBATE', 'PAPER_INTRADAY_PREOPEN_RECOVERED', 'PAPER_INTRADAY_REBATE_ON_SMALLER_LEG', 'PAPER_INTRADAY_REVALIDATION_PROBE_FAILED', 'PAPER_INTRADAY_SCAN_SECONDS', 'PAPER_IOL_COST_RECEIPT_INVALID', 'PAPER_MAX_HOLD_MINUTES', 'PAPER_MAX_POSITIONS_PER_SECTOR', 'PAPER_MODELED_NOT_ACCOUNT_MOVEMENT', 'PAPER_ONLY_INDEPENDENT_ADMISSION_REQUIRED', 'PAPER_PREOPEN_BUILD_IDENTITY_MISSING', 'PAPER_PREOPEN_GATE_UNAVAILABLE', 'PAPER_PREOPEN_PROVIDER_MISMATCH', 'PAPER_PREOPEN_PROVIDER_UNAVAILABLE', 'PAPER_PREOPEN_RECEIPT_CHANGED', 'PAPER_PREOPEN_RECEIPT_INVALID', 'PAPER_PREOPEN_RECEIPT_UNSAFE', 'PAPER_PREOPEN_RELEASE_MISMATCH', 'PAPER_PREOPEN_RELEASE_REVALIDATION_INVALID', 'PAPER_PREOPEN_TRADE_DAY_MISMATCH', 'PAPER_PREOPEN_WINDOW_INVALID', 'PAPER_PREVIOUS_SALE_FEE_MISMATCH', 'PAPER_REAL_ORDERS_COUNTER_INVALID', 'PAPER_REAL_ORDERS_COUNTER_REGRESSION', 'PAPER_RELEASE_REVALIDATION', 'PAPER_RELEASE_REVALIDATION_CANDIDATE_CHANGED', 'PAPER_RELEASE_REVALIDATION_DAILY_GATE_INVALID', 'PAPER_RELEASE_REVALIDATION_DAILY_GATE_UNAVAILABLE', 'PAPER_RELEASE_REVALIDATION_OUTSIDE_SESSION', 'PAPER_RELEASE_REVALIDATION_ROOTLESS_REQUIRED', 'PAPER_ROOTLESS_CANONICAL_PATH_REQUIRED', 'PAPER_RUNTIME_DATASET_UNTRUSTED', 'PAPER_RUNTIME_IDENTITY_UNAVAILABLE', 'PAPER_RUNTIME_STATE_NOT_SAFE', 'PAPER_RUNTIME_WRITE_LOCK_REQUIRED', 'PAPER_SCALPING_MAX_HOLD_MINUTES', 'PAPER_SCALPING_MAX_OPEN_POSITIONS', 'PAPER_SCALPING_MAX_SPREAD', 'PAPER_SCALPING_MIN_NET_MARGIN', 'PAPER_SCALPING_MODE', 'PAPER_SCALPING_RISK_PER_TRADE', 'PAPER_SCALPING_SCORE_THRESHOLD', 'PAPER_SCALPING_STOP_LOSS_PCT', 'PAPER_SCALPING_TARGET_GAIN_PCT', 'PAPER_SETTLEMENT', 'PAPER_SPECIALIZED_BUY_DECISION_MISSING', 'PAPER_SPECIALIZED_DECISION_KEY_MISMATCH', 'PAPER_SPECIALIZED_DECISION_VERIFICATION_FAILED', 'PAPER_SPECIALIZED_FROZEN_DECISION_MISMATCH', 'PAPER_SPECIALIZED_ROUTE_OR_AUTHORITY_MISMATCH', 'PAPER_SPECIALIZED_STRATEGY_EVIDENCE_MISSING', 'PAPER_SPOT_CARRY_POLICY', 'PAPER_SQLITE_WAL_INIT_FAILED', 'PAPER_SQLITE_WAL_REQUIRED', 'PAPER_T10_OUTSIDE_SCHEDULE', 'PAPER_TRADE_MAX_AGE_SECONDS', 'PAPER_V17_CHILD_DATABASE_REPLACED', 'PAPER_V2_PREOPEN_ROOT_DIRECTORY_UNTRUSTED', 'PAPER_V2_ROOT_GATE_PATH_REQUIRED', 'QUOTE_IDENTITY_MISMATCH', 'QUOTE_INVALID', 'QUOTE_MISSING', 'QUOTE_OPENING', 'RISK_CHECKED_NEXT_SESSION', 'SCALPING_BASELINE', 'SCALPING_BOOK_CHANGED_BEFORE_FILL', 'SCALPING_BOOK_CONTRACT_CHANGED', 'SCALPING_BOOK_CONTRACT_IDENTITY_MISMATCH', 'SCALPING_BOOK_CONTRACT_INVALID', 'SCALPING_BOOK_DEPTH_UNAVAILABLE', 'SCALPING_CANDIDATE_BEFORE_CAPABILITY_RECOVERY', 'SCALPING_DIAGNOSTIC_INPUT_INVALID', 'SCALPING_ETF_RANGE_EVIDENCE_INVALID', 'SCALPING_ETF_RANGE_EVIDENCE_MISMATCH', 'SCALPING_ETF_RANGE_EVIDENCE_MISSING', 'SCALPING_ETF_RANGE_PENDING_SIZE', 'SCALPING_EVENT_RANGE_SCREEN_V1', 'SCALPING_EXACT_LOT_UNAVAILABLE', 'SCALPING_HF3_NATIVE_V2', 'SCALPING_HOT', 'SCALPING_INTRADAY_REBATE_POLICY_UNAVAILABLE', 'SCALPING_INTRADAY_SOURCE_UNAVAILABLE', 'SCALPING_MAX_HOLD_PAPER', 'SCALPING_NATIVE_EVIDENCE_CLOCK_INVALID', 'SCALPING_NATIVE_EVIDENCE_HASH_INVALID', 'SCALPING_NATIVE_EVIDENCE_IDENTITY_MISMATCH', 'SCALPING_NATIVE_EVIDENCE_MISMATCH', 'SCALPING_NATIVE_EVIDENCE_UNAVAILABLE', 'SCALPING_PAPER', 'SCALPING_PAPER_FILLED_BUY', 'SCALPING_PAPER_PROMOTION', 'SCALPING_POSITION_LIMIT', 'SCALPING_SCORE_BELOW_THRESHOLD', 'SCALPING_STRATEGY_REQUIRED', 'SCALPING_VISIBLE_DEPTH_BELOW_CONTRACT_LOT', 'SECTOR_BLOCKED', 'SECTOR_CONTEXT_UNAVAILABLE_BINDING', 'SECTOR_UNVERIFIED', 'SESSION_ONLY', 'SIGNAL_CANDIDATE', 'SIGNAL_EVENT_GAP_EXCESSIVE', 'SIGNAL_EVENT_INTERVAL_TOO_SHORT', 'SIGNAL_EVENT_SOURCE_STALE', 'SIGNAL_EVENT_SPAN_INSUFFICIENT', 'SIGNAL_FAMILY', 'SIGNAL_HOLD', 'SIGNAL_INPUTS', 'SIGNAL_NOT_REPEATED', 'SIGNAL_REOBSERVED', 'SIGNAL_TEMPORAL_CONTRACT', 'SIGNAL_TEMPORAL_EVIDENCE_UNVERIFIED', 'SIGNAL_TEMPORAL_READY', 'SIGNAL_WARMUP', 'SPOT_BOOK_CHANGED_BEFORE_FILL', 'SPOT_BOOK_DEPTH_CHANGED', 'SPOT_BOOK_SOURCE_UNAVAILABLE', 'SPOT_EXECUTION_GRID_NOT_KNOWN_OR_EFFECTIVE', 'SPOT_MOMENTUM_BASELINE', 'SPOT_POSITION_PRICE_GRID_IDENTITY_MISMATCH', 'STOP_PAPER', 'TAKE_PROFIT_PAPER', 'TAKE_PROFIT_SHADOW', 'TAKE_PROFIT_SHADOW_ERROR', 'TRADE_TIME_FUTURE'))

def decision_family(key,symbol,fi_family,fi_identity_family):
    if isinstance(key,str) and key.startswith("FI_SELL:"):
        return (fi_family if isinstance(fi_family,str) and fi_family in {"BONOS","LETRAS","OBLIGACIONES"}
                and fi_identity_family==fi_family else "UNCLASSIFIED")
    if isinstance(key,str) and isinstance(symbol,str):
        parts=key.split(":",4)
        if len(parts)>=4 and parts[1]==symbol and parts[2] in DECISION_FAMILIES:
            return parts[2]
    return "UNCLASSIFIED"

def decision_day_audit(db,low,cut,deadline):
    """Read declared HOLD/BUY/SELL rows; no release lineage inference."""
    low=datetime.fromisoformat(low) if isinstance(low,str) else low
    if low.tzinfo is None or cut.tzinfo is None or low>cut:
        raise ValueError("DECISION_AUDIT_CLOCK_UNVERIFIED")
    args=((low-timedelta(seconds=1)).isoformat(),(cut+timedelta(seconds=1)).isoformat(),DECISION_CAP+1)
    # SQLite julianday may round fractional seconds. Pad the index interval,
    # then recheck the actual aware clock in Python before counting.
    columns="""decided_at,CASE WHEN length(CAST(decision_key AS BLOB))<=1024 THEN decision_key END,
       CASE WHEN length(CAST(symbol AS BLOB))<=80 THEN symbol END,action,
       CASE WHEN length(CAST(reason AS BLOB))<=96 THEN reason END,
       CASE WHEN action='SELL' AND decision_key GLOB 'FI_SELL:*' AND length(CAST(features_json AS BLOB))<=65536
            AND json_valid(features_json) THEN json_extract(features_json,'$.family') END,
       CASE WHEN action='SELL' AND decision_key GLOB 'FI_SELL:*' AND length(CAST(features_json AS BLOB))<=65536
            AND json_valid(features_json) THEN json_extract(features_json,'$.fixed_income_market_sale.identity[1]') END"""
    statements=(
      ("HOLD","idx_decision_hold_session","SEARCH",("HOLD",),
       "SELECT "+columns+""" FROM paper_decisions INDEXED BY idx_decision_hold_session
       WHERE source='PRODUCTION_PAPER' AND action='HOLD'
       AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<=julianday(?)
       ORDER BY julianday(decided_at) DESC LIMIT ?"""),
      ("BUY_SELL","idx_paper_retrospective_intents","SCAN",("BUY","SELL"),
       "SELECT "+columns+""" FROM paper_decisions INDEXED BY idx_paper_retrospective_intents
       WHERE source='PRODUCTION_PAPER' AND action IN ('BUY','SELL')
       AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<=julianday(?)
       ORDER BY id DESC LIMIT ?"""))
    actions=Counter();causes=Counter();latest=None;first=None;sections=[];total=0;vm=0
    def guard():
        nonlocal vm
        vm+=4000
        return int(clock.monotonic()>=deadline or vm>=DECISION_VM_BUDGET)
    db.set_progress_handler(guard,4000)
    try:
        for label,index,operation,allowed,query in statements:
            section={"scope":label,"index":index,"plan":"NO_VERIFICADO","status":"NO_VERIFICADO",
                     "eligible_rows":0,"projected_rows":0,"out_of_exact_window":0,"unverified_clocks":0,
                     "unclassified_families":0,"unclassified_reasons":0,"partial_reason":None}
            sections.append(section)
            if total>=DECISION_CAP:
                section["partial_reason"]="DECISION_GLOBAL_ROW_CAP";continue
            if clock.monotonic()>=deadline or vm>=DECISION_VM_BUDGET:
                section["partial_reason"]="DECISION_READ_BUDGET";continue
            try:
                plan=db.execute("EXPLAIN QUERY PLAN "+query,args).fetchall()
                if not (0<len(plan)<=8 and any(operation in r[3] and ("USING INDEX "+index) in r[3] for r in plan)):
                    section["partial_reason"]="DECISION_INDEX_PLAN_UNVERIFIED";continue
                section["plan"]="HOLD_INDEX_RANGE" if label=="HOLD" else "INTENT_PARTIAL_INDEX_SCAN"
                for stamp,key,symbol,action,reason,fi_family,fi_identity in db.execute(query,args):
                    section["projected_rows"]+=1
                    if section["projected_rows"]>DECISION_CAP or total>=DECISION_CAP:
                        section["partial_reason"]="DECISION_ROW_CAP";break
                    if clock.monotonic()>=deadline or vm>=DECISION_VM_BUDGET:
                        section["partial_reason"]="DECISION_READ_BUDGET";break
                    try:
                        t=datetime.fromisoformat(stamp)
                        if t.tzinfo is None:raise ValueError("DECISION_CLOCK_UNVERIFIED")
                    except (TypeError,ValueError,OverflowError):
                        section["unverified_clocks"]+=1;continue
                    if not low<=t<=cut:
                        section["out_of_exact_window"]+=1;continue
                    if action not in allowed:
                        section["partial_reason"]="DECISION_ACTION_UNVERIFIED";break
                    family=decision_family(key,symbol,fi_family,fi_identity)
                    why=reason if isinstance(reason,str) and reason in DECISION_REASON_LITERALS else "UNCLASSIFIED"
                    section["unclassified_families"]+=int(family=="UNCLASSIFIED")
                    section["unclassified_reasons"]+=int(why=="UNCLASSIFIED")
                    section["eligible_rows"]+=1;total+=1
                    actions[(family,action)]+=1;causes[(family,action,why)]+=1
                    t=t.astimezone(timezone.utc).isoformat()
                    first=min(first or t,t);latest=max(latest or t,t)
                if section["unverified_clocks"] and section["partial_reason"] is None:
                    section["partial_reason"]="DECISION_CLOCK_UNVERIFIED"
                if section["partial_reason"] is None:
                    section["status"]="OBSERVED"
            except sqlite3.Error as exc:
                section["partial_reason"]=("DECISION_SQLITE_INTERRUPT" if getattr(exc,"sqlite_errorname",None)=="SQLITE_INTERRUPT"
                                           else "DECISION_SQLITE_UNVERIFIED")
    finally:
        # Restore the caller's original deadline handler for other sections;
        # do not extend this section's wall-clock budget.
        # In the embedded reader the outer deadline changes between parts.
        db.set_progress_handler(None,0)
    return {"status":"OBSERVED" if all(s["status"]=="OBSERVED" for s in sections) else "NO_VERIFICADO",
            "scope":"CURRENT_ART_DAY_PERSISTED_HOLD_BUY_SELL_ACTIONS_ONLY_ALL_RELEASES_NOT_CURRENT_RELEASE_ATTRIBUTION",
            "clock_scope":"PARSEABLE_INDEXED_JULIANDAY_AND_EXACT_AWARE_CUT; INVALID_JD_OUTSIDE_SCOPE",
            "reason_scope":"EXACT_ALLOWLISTED_PRODUCT_REASON_LITERALS; OTHER_TEXT_UNCLASSIFIED",
            "start_utc":low.astimezone(timezone.utc).isoformat(),"cut_utc":cut.astimezone(timezone.utc).isoformat(),
            "first":first,"last":latest,"rows":total,"row_cap":DECISION_CAP,
            "vm_budget":DECISION_VM_BUDGET,"vm_sampled":vm,"sections":sections,
            "by_action":[{"key":list(k),"n":v} for k,v in actions.most_common()],
            "top_causes":[{"key":list(k),"n":v} for k,v in causes.most_common(50)],
            "cause_groups_omitted":max(0,len(causes)-50)}

assert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"
assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"),os.getenv("POROTA_RC6_MARKET_PROVIDER"))==(*sys.argv[1:3],"IOL_REST")
os.nice(8)
tz=ZoneInfo("America/Argentina/Buenos_Aires")
mode=sys.argv[4];assert mode in ("postdeploy","baseline_diagnostic")
installed=datetime.fromisoformat(sys.argv[3]);now=datetime.now(timezone.utc)
assert installed.tzinfo is not None and now>=installed
out={"scope":"LIVE_WHEEL_CURRENT_ART_DAY_READ_ONLY","phase":mode,"source_sha":sys.argv[1],"source_tree":sys.argv[2],
     "new_install_at_utc":iso(sys.argv[3]),"cut_at_utc":now.isoformat(),"days":[],"query_only":True,"real_orders_sent":0}
with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA query_only=ON");assert db.execute("PRAGMA query_only").fetchone()[0]==1
    db.execute("BEGIN")
    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    end=clock.monotonic()+75;deadline=end
    db.set_progress_handler(lambda:int(clock.monotonic()>deadline),4000)
    def part(target,name,fn,seconds):
        global deadline
        deadline=min(end,clock.monotonic()+seconds)
        try:
            assert clock.monotonic()<deadline
            target[name]=fn()
        except Exception as ex:target[name]={"status":"NO_VERIFICADO","error":type(ex).__name__,"sqlite_error":getattr(ex,"sqlite_errorname",None)}
    def decisions_today():
        low=datetime.combine(now.astimezone(tz).date(),time(),tz).isoformat()
        try:return decision_day_audit(db,low,now,deadline)
        finally:db.set_progress_handler(lambda:int(clock.monotonic()>deadline),4000)
    part(out,"decisions_today",decisions_today,4)
    for n in range(1):
        day=now.astimezone(tz).date()
        low=datetime.combine(day,time(),tz).isoformat();high=datetime.combine(day+timedelta(days=1),time(),tz).isoformat()
        row={"session_date_art":day.isoformat(),"start_utc":iso(low),"end_exclusive_utc":iso(high)}
        def ledger():
            ps=limited(db.execute("""SELECT symbol,asset_class,settlement,currency,market,paper_id,opened_at,closed_at,status,close_reason,net_pnl,entry_cost,exit_cost,"""+
              project("features_json",("$.performance_lineage.git_sha","$.performance_lineage.candidate_tree_sha","$.performance_lineage.source_status"))+
              """ FROM paper_positions WHERE source='PRODUCTION_PAPER' AND julianday(opened_at)<julianday(?) AND (closed_at IS NULL OR julianday(closed_at)>=julianday(?)) LIMIT 1001""",(high,low)),1000)
            fs=limited(db.execute("""SELECT f.paper_id,f.filled_at,f.side,f.quantity,f.price,f.costs,f.slippage,p.symbol,p.asset_class,p.settlement,p.currency,p.market
              FROM paper_fills f JOIN paper_positions p USING(paper_id) WHERE f.source='PRODUCTION_PAPER' AND p.source=f.source
              AND julianday(f.filled_at)>=julianday(?) AND julianday(f.filled_at)<julianday(?) LIMIT 2001""",(low,high)),2000)
            positions=[];fills=[];summary=defaultdict(Counter);lineages=Counter();quantities=defaultdict(lambda:defaultdict(Decimal));costs=defaultdict(Decimal)
            for p in ps:
                c=summary[(tag(p["asset_class"]),tag(p["currency"]))]
                opened=datetime.fromisoformat(p["opened_at"]).astimezone(tz).date()==day
                closed=bool(p["closed_at"] and datetime.fromisoformat(p["closed_at"]).astimezone(tz).date()==day)
                c["opened"]+=int(opened);c["closed"]+=int(closed)
                if closed:
                    net=Decimal(num(p["net_pnl"]));c["wins"]+=int(net>0);c["net"]+=net;c["fees"]+=Decimal(num(p["entry_cost"]))+Decimal(num(p["exit_cost"]))
                s,tr,proof=p[-3],p[-2],p[-1]
                ok=bool(sha(s) and sha(tr) and proof=="FROZEN_CANDIDATE_PYTHON_CLOSURE_VERIFIED")
                lineages[(s if ok else None,tr if ok else None)]+=1
                positions.append({"ref":ident(p["paper_id"]),"key":[tag(p[k]) for k in ("symbol","asset_class","settlement","currency","market")],
                    "opened_at":iso(p["opened_at"]),"closed_at":iso(p["closed_at"]),"close_reason":tag(p["close_reason"]),"current_record_status":tag(p["status"]),
                    "crosses_start":datetime.fromisoformat(p["opened_at"])<datetime.fromisoformat(low),"net":num(p["net_pnl"]) if closed else None,
                    "entry_sha":s if ok else None,"entry_tree":tr if ok else None,"entry_source_status":proof if ok else "NO_VERIFICADO"})
            for f in fs:
                ref=ident(f["paper_id"]);side=tag(f["side"])
                fills.append({"ref":ref,"side":side,"key":[tag(f[k]) for k in ("symbol","asset_class","settlement","currency","market")],
                    "filled_at":iso(f["filled_at"]),"quantity":num(f["quantity"]),"price":num(f["price"]),"costs":num(f["costs"]),"slippage":num(f["slippage"])})
                quantities[ref][side]+=Decimal(num(f["quantity"]));costs[ref]+=Decimal(num(f["costs"]))
            # Exact fill conservation and financial fee reconciliation over each historical closed position.
            assert len(positions)==len({p["ref"] for p in positions})
            for p in ps:
                ref=ident(p["paper_id"])
                if p["closed_at"] and datetime.fromisoformat(p["closed_at"]).astimezone(tz).date()==day and datetime.fromisoformat(p["opened_at"]).astimezone(tz).date()==day:
                    q=quantities[ref];assert set(q)=={"BUY_SIMULATED","SELL_SIMULATED"} and q["BUY_SIMULATED"]==q["SELL_SIMULATED"]>0
                    assert costs[ref]==Decimal(num(p["entry_cost"]))+Decimal(num(p["exit_cost"]))
            sums=[{"family":k[0],"currency":k[1],**{x:num(y) if isinstance(y,Decimal) else y for x,y in c.items()}} for k,c in sorted(summary.items(),key=str)]
            for r in sums:
                r.setdefault("net","0");r.setdefault("fees","0");r.setdefault("wins",0)
            census={"positions":len(positions),"closed":sum(r["closed"] for r in sums),"wins":sum(r["wins"] for r in sums),"fills":len(fills),
                "net":str(sum(Decimal(r["net"]) for r in sums)),"fees":str(sum(Decimal(r["fees"]) for r in sums)),
                "fills_digest":digest(fills),"positions_digest":digest(positions),"summary_digest":digest(sums)}
            return {"status":"OBSERVED","census":census,"summary":sums,"historical_entry_lineages":[{"source_sha":s,"source_tree":tr,"positions":c} for (s,tr),c in lineages.items()],
                    "closed_quantities_and_fees_reconciled":True}
        part(row,"ledger",ledger,3)
        def causal():
            # Only historical BUY intents and their gate evidence; never raw reader_detail/payload.
            paths=tuple("$.exit_admission."+k for k in ("evaluated_at","reason","locked","supervisor_state","supervisor_heartbeat_at","supervisor_age_us","reader_state","reader_heartbeat_at","reader_age_us"))
            query="""SELECT d.decided_at,d.decision_key,g.final_result,g.reason,"""+project("g.detail_json",paths)+"""
                 FROM paper_decisions d INDEXED BY idx_paper_retrospective_intents LEFT JOIN trade_gate_evaluations g ON d.decision_key=g.decision_key
                 WHERE d.source='PRODUCTION_PAPER' AND d.action IN ('BUY','SELL') AND d.action='BUY'
                 AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?) LIMIT 1001"""
            counts=Counter();exit_counts=Counter();proof=[];total=0
            def age(v):return v if type(v)is int and abs(v)<=366*86400*1000000 else None
            for t,key,result,reason,ev,why,locked,sstate,sat,sage,rstate,rat,rage in limited(db.execute(query,(low,high)),1000):
                total+=1
                parts=key.split(":",6)
                family=tag(parts[2]) if len(parts)>=6 else "UNCLASSIFIED"
                counts[(family,tag(result),tag(reason))]+=1
                if ev is None:continue
                exit_counts[(family,tag(why),locked==1,tag(sstate),tag(rstate))]+=1
                if tag(why)!="READY" or tag(result)=="OPENED_SIMULATED":
                    proof.append({"ref":ident(key),"at":iso(t),"family":family,"result":tag(result),"exit_at":iso(ev),"exit_reason":tag(why),"locked":locked==1,
                       "supervisor_state":tag(sstate),"supervisor_at":iso(sat),"supervisor_age_us":age(sage),"reader_state":tag(rstate),"reader_at":iso(rat),"reader_age_us":age(rage)})
            return {"status":"OBSERVED","scope":"PERSISTED_BUY_INTENT_GATE_JSON_ONLY_NO_HISTORICAL_FABRICATION","buy_intents":total,
               "gate_counts":[{"key":list(k),"count":n} for k,n in counts.most_common()],
               "exit_receipt_counts":[{"key":list(k),"count":n} for k,n in exit_counts.most_common()],
               "clock_receipts_count":len(proof),"missing_exit_receipt":total-sum(exit_counts.values())}
        part(row,"causal_buy_gate",causal,4)
        def scanner_rca():
            # Bounded, newest native scanner cycles. This is not a full-day censo,
            # and the earlier release is not silently counted as current evidence.
            fams=("ACCIONES","CEDEARS","ETFS","BONOS","LETRAS","OBLIGACIONES","OPCIONES")
            names=("before_trade_at","before_received_at","after_trade_at","after_received_at","quote_started_at","quote_received_at")
            fields=("request[1]","stage","reason","first_veto","scanner_reason","signal_veto","gate_veto","budget_cause","scanner_turn","action","read_started","fresh_pair")
            paths=list(fields)+["source_evidence."+n for n in names]+["request","identity"]
            packed=",".join("json_extract(j.value,'$."+p+"')" for p in paths)
            source="substr(detail,instr(detail,'{'))"
            q="""WITH cycles AS (
                 SELECT rowid AS cycle_id,started_at,CASE WHEN instr(detail,'{')>0 AND length(CAST(detail AS BLOB))<=1048576 AND json_valid("""+source+""") THEN """+source+""" END AS data
                 FROM universe_cycle_metrics WHERE julianday(started_at)>=julianday(?) AND julianday(started_at)<julianday(?) ORDER BY rowid DESC LIMIT 128
               ) SELECT cycle_id,started_at,json_extract(data,'$.paper_family_scan.source_sha'),json_extract(data,'$.paper_family_scan.source_tree'),
                   json_extract(data,'$.paper_family_scan.selected'),json_type(data,'$.paper_family_scan.outcomes'),json_extract(data,'$.paper_family_scan.eligible'),
                   (SELECT json_group_array(json_array("""+packed+""")) FROM json_each(data,'$.paper_family_scan.outcomes') j) FROM cycles ORDER BY cycle_id DESC"""
            groups={};bad=0;cycles=0;chars=0;older=0;causes=Counter();boundary=None;first=None;stop=None;latest_eligible=None
            def percentile(vals,q):return sorted(vals)[min(len(vals)-1,int((len(vals)-1)*q))] if vals else None
            try:
                for cycle_id,t,s,tr,selected,otype,eligible,raw in db.execute(q,(low,high)):
                    if clock.monotonic()>=deadline:
                        stop="SCANNER_READ_DEADLINE";break
                    if chars+len(raw or "")>6*1024*1024:
                        stop="SCANNER_PROJECTION_BYTE_BUDGET";break
                    cycles+=1;chars+=len(raw or "");first=cycle_id if first is None else first;boundary=cycle_id
                    if not sha(s) or not sha(tr) or selected is None or otype!="array":
                        bad+=1;causes["SCANNER_CYCLE_SCHEMA_UNVERIFIED"]+=1;continue
                    if (s,tr)!=tuple(sys.argv[1:3]):
                        older+=1;continue
                    if latest_eligible is None:
                        latest_eligible={"status":"NO_VERIFICADO","cycle_at":iso(t),"scope":"LATEST_CYCLE_ELIGIBLE_NOT_DISTINCT_COVERAGE"}
                        try:
                            d=json.loads(eligible)
                            if isinstance(d,dict) and all(f in fams and type(v) is int and v>=0 for f,v in d.items()):
                                latest_eligible.update(status="OBSERVED",by_family=d,total=sum(d.values()))
                        except (TypeError,ValueError):pass
                    try:
                        planned=json.loads(selected);rows=json.loads(raw)
                        if not isinstance(planned,dict) or not isinstance(rows,list) or any(not isinstance(r,list) or len(r)!=len(paths) for r in rows):
                            raise ValueError("SCANNER_ROW_SCHEMA_UNVERIFIED")
                        if len(rows)>128:raise ValueError("SCANNER_OUTCOME_ROW_BUDGET")
                        if any(r[0] not in fams for r in rows):raise ValueError("SCANNER_FAMILY_UNSUPPORTED")
                        if any(f not in fams or type(v) is not int or v<0 for f,v in planned.items()):raise ValueError("SCANNER_PLAN_SCHEMA_UNVERIFIED")
                        if dict(Counter(r[0] for r in rows))!={f:v for f,v in planned.items() if v}:raise ValueError("SCANNER_PLAN_OUTCOME_COUNT_MISMATCH")
                        requests=[r[-2] for r in rows]
                        if any(not isinstance(r,list) or len(r)!=3 or not all(isinstance(p,str) and p for p in r) for r in requests):raise ValueError("SCANNER_REQUEST_SCHEMA_UNVERIFIED")
                        if len(set(map(tuple,requests)))!=len(requests):raise ValueError("SCANNER_DUPLICATE_REQUEST")
                    except (ValueError,TypeError,KeyError) as exc:
                        known={"SCANNER_ROW_SCHEMA_UNVERIFIED","SCANNER_OUTCOME_ROW_BUDGET","SCANNER_FAMILY_UNSUPPORTED","SCANNER_PLAN_SCHEMA_UNVERIFIED","SCANNER_PLAN_OUTCOME_COUNT_MISMATCH","SCANNER_REQUEST_SCHEMA_UNVERIFIED","SCANNER_DUPLICATE_REQUEST"}
                        bad+=1;causes[str(exc) if str(exc) in known else "SCANNER_JSON_UNVERIFIED"]+=1;continue
                    g=groups.setdefault((s,tr),{"cycles":0,"families":{}});g["cycles"]+=1
                    for f,stage,reason,first_veto,sc,signal,gate,budget,turn,action,started,fresh,*tail in rows:
                        clocks=tail[:len(names)];request,identity=tail[len(names):]
                        x=g["families"].setdefault(f,{"selected":0,"reads":0,"fresh":0,"causes":Counter(),"clock_receipts":Counter(),"field_coverage":Counter(),"durations":defaultdict(list),"samples":{},"exact_identities":{},"identity_unverified":0})
                        x["selected"]+=1;x["reads"]+=int(started==1);x["fresh"]+=int(fresh==1)
                        why=(tag(turn),tag(stage),tag(first_veto),tag(reason),tag(sc),tag(signal),tag(gate),tag(budget),tag(action));x["causes"][why]+=1
                        # Do not identify an instrument by ticker alone. Only the exact
                        # persisted 5-part native key can be attributed; no raw key is exported.
                        if (isinstance(identity,list) and len(identity)==5 and all(isinstance(p,str) and tag(p)==p and p not in ("UNKNOWN","NO_VERIFICADO","UNCLASSIFIED") for p in identity)
                                and isinstance(request,list) and request==[identity[0],f,identity[4]] and identity[1]==f):
                            ref=hashlib.sha256(canonical(identity).encode()).hexdigest()
                            i=x["exact_identities"].setdefault(ref,{"selected":0,"reads":0,"fresh":0,"causes":Counter()})
                            i["selected"]+=1;i["reads"]+=int(started==1);i["fresh"]+=int(fresh==1);i["causes"][why]+=1
                        else:x["identity_unverified"]+=1
                        if reason!="IOL_TRADE_QUOTE_MISMATCH":continue
                        x["clock_receipts"]["mismatch_total"]+=1
                        val={}
                        for name,raw_clock in zip(names,clocks):
                            if raw_clock:
                                try:val[name]=iso(raw_clock)
                                except (TypeError,ValueError,AssertionError):x["clock_receipts"]["invalid_clock"]+=1
                        for key in val:x["field_coverage"][key]+=1
                        label="all_six" if len(val)==6 else "partial" if val else "absent"
                        x["clock_receipts"][label]+=1
                        if val and label not in x["samples"]:x["samples"][label]={"cycle_at":iso(t),"clocks":val}
                        def delta(a,b):return round((datetime.fromisoformat(val[a])-datetime.fromisoformat(val[b])).total_seconds()*1000,3)
                        for name,a,b in (("rest_roundtrip_ms","quote_received_at","quote_started_at"),("before_ws_transport_ms","before_received_at","before_trade_at"),("after_ws_transport_ms","after_received_at","after_trade_at"),("after_receipt_minus_rest_start_ms","after_received_at","quote_started_at"),("after_trade_minus_before_trade_ms","after_trade_at","before_trade_at")):
                            if a in val and b in val:x["durations"][name].append(delta(a,b))
                        if len(val)==6 and val["before_received_at"]<=val["quote_started_at"]<val["after_received_at"]<=val["quote_received_at"] and val["before_trade_at"]<val["after_trade_at"]:
                            x["clock_receipts"]["trade_crossed_rest_window"]+=1
            except sqlite3.Error as exc:
                # The same existing query deadline still interrupts SQLite. Preserve
                # accumulated evidence, do not promote a partial read to complete.
                stop="SCANNER_SQLITE_INTERRUPT" if getattr(exc,"sqlite_errorname",None)=="SQLITE_INTERRUPT" else "SCANNER_SQLITE_UNVERIFIED"
            releases=[];detail_chars=0;omitted_identities=0
            for (s,tr),g in groups.items():
                for x in g["families"].values():
                    x["causes"]=[{"key":list(k),"count":v} for k,v in x["causes"].most_common()]
                    x["durations"]={k:{"n":len(v),"min_ms":min(v),"p50_ms":percentile(v,.5),"p95_ms":percentile(v,.95),"max_ms":max(v)} for k,v in x["durations"].items()}
                    x["exact_identity_count"]=len(x["exact_identities"])
                    # Bounded projection: report every hashed key in the recent window,
                    # and distinguish key-level attribution from unverified receipts.
                    for key,i in list(x["exact_identities"].items()):
                        i["causes"]=[{"key":list(k),"count":v} for k,v in i["causes"].most_common()]
                        size=len(canonical({key:i}))
                        if detail_chars+size>1024*1024:
                            omitted_identities+=1;del x["exact_identities"][key]
                        else:detail_chars+=size
                    x["exact_identity_rows_reported"]=len(x["exact_identities"])
                releases.append({"source_sha":s,"source_tree":tr,**g})
            if omitted_identities and stop is None:stop="SCANNER_IDENTITY_OUTPUT_BUDGET"
            return {"status":"OBSERVED" if groups and not bad and not stop else "NO_VERIFICADO","scope":"NEWEST_MAX_128_CYCLES_CURRENT_RELEASE_ONLY_NOT_UNIVERSE_CENSUS","cycles":cycles,"current_cycles":sum(g["cycles"] for g in groups.values()),"other_release_cycles":older,"unverified_cycles":bad,"unverified_reasons":dict(causes),"partial_reason":stop,"projected_chars":chars,"omitted_identity_rows":omitted_identities,"latest_eligible":latest_eligible or {"status":"NO_VERIFICADO"},
                "cause_key":["scanner_turn","stage","first_veto","reason","scanner_reason","signal_veto","gate_veto","budget_cause","action"],"releases":releases,"six_clock_scope":"PERSISTED_GATEWAY_MISMATCH_DIAGNOSTIC_ONLY; NO RAW PROVIDER VALUES OR SUCCESSFUL-PAIR CLOCK INFERENCE"}
        part(row,"family_scanner_rca",scanner_rca,9)
        def independent_rca():
            attempts=[];request="paper-caucion-cash-sweep:"+day.isoformat()+":ARS:v1"
            for t,st,code,reject in limited(db.execute("""SELECT evaluated_at,status,code,CASE WHEN length(result_json)<=65536 AND json_valid(result_json) THEN json_extract(result_json,'$.offer_rejections') END
              FROM paper_caucion_cash_sweep_attempts WHERE request_id=? AND julianday(evaluated_at)>=julianday(?) AND julianday(evaluated_at)<julianday(?) LIMIT 513""",(request,low,high)),512):
                vals=json.loads(reject) if reject else []
                assert isinstance(vals,list) and len(vals)<=32
                attempts.append({"at":iso(t),"state":tag(st),"code":tag(code),"offer_rejections":[tag(v) for v in vals]})
            future=Counter();ticks=Counter()
            for t,st,contracts in limited(db.execute("""SELECT event_at,CASE WHEN length(detail)<=8192 AND json_valid(detail) THEN json_extract(detail,'$.state') END,
                CASE WHEN length(detail)<=8192 AND json_valid(detail) THEN json_extract(detail,'$.observed_contracts') END
                FROM paper_events INDEXED BY idx_shadow_event_type_at_jd WHERE source='PRODUCTION_PAPER' AND event_type='A3_FUTURES_PAPER_SOURCE'
                AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?) LIMIT 513""",(low,high)),512):
                members=json.loads(contracts) if contracts else []
                assert isinstance(members,list) and len(members)<=3
                future[(tag(st),len(members))]+=1
            for t,st,code,cut,release in limited(db.execute("""SELECT event_at,CASE WHEN length(detail)<=1048576 AND json_valid(detail) THEN json_extract(detail,'$.state') END,
               CASE WHEN length(detail)<=1048576 AND json_valid(detail) THEN json_extract(detail,'$.code') END,
               CASE WHEN length(detail)<=1048576 AND json_valid(detail) THEN json_extract(detail,'$.truncated_instruments') END,
               CASE WHEN length(detail)<=1048576 AND json_valid(detail) THEN json_extract(detail,'$.release.source_sha') END
               FROM paper_events INDEXED BY idx_shadow_event_type_at_jd WHERE source='PRODUCTION_PAPER' AND event_type='FCI_PAPER_TICK'
               AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?) LIMIT 513""",(low,high)),512):
                ticks[(tag(st),tag(code),cut if type(cut)is int else 0,sha(release))]+=1
            future_holds=Counter()
            for t,key,reason,ev,reader,sup in limited(db.execute("""SELECT decided_at,decision_key,reason,"""+project("features_json",("$.exit_admission.evaluated_at","$.exit_admission.reader_state","$.exit_admission.supervisor_state"))+"""
              FROM paper_decisions INDEXED BY idx_decision_hold_session WHERE source='PRODUCTION_PAPER' AND action='HOLD'
              AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<julianday(?) AND instr(decision_key,':FUTUROS:')>0 LIMIT 2049""",(low,high)),2048):
                future_holds[(tag(reason),tag(reader),tag(sup),bool(ev))]+=1
            # Day's immutable FCI cash movements and state at both boundaries from one compact read.
            events=limited(db.execute("""SELECT lifecycle_id,from_state,to_state,amount,occurred_at FROM paper_family_lifecycle_events
               WHERE family='FCI' AND julianday(occurred_at)<julianday(?) ORDER BY julianday(occurred_at),rowid LIMIT 2049""",(high,)),2048)
            before={};after={};movements=[];cash=Decimal(0)
            for k,fr,to,amount,t in events:
                ident_key=ident(k);after[ident_key]=tag(to)
                if datetime.fromisoformat(t)<datetime.fromisoformat(low):before[ident_key]=tag(to)
                else:
                    cash+=Decimal(num(amount));movements.append({"ref":ident_key,"from_state":tag(fr),"to_state":tag(to),"cash_effect":num(amount),"at":iso(t)})
            return {"status":"OBSERVED","caucion":{"attempts":sorted(attempts,key=lambda v:v["at"]),"attempt_scope":"DISTINCT_RESULT_DIGESTS",
               "per_tenor_for_past_wheel":"NO_VERIFICADO_FROM_ATTEMPT_TABLE","allocations":db.execute("SELECT count(*) FROM paper_caucion_allocations WHERE request_id=?",(request,)).fetchone()[0],
               "crossing_positions":db.execute("SELECT count(*) FROM paper_cauciones WHERE julianday(opened_at)<julianday(?) AND (settled_at IS NULL OR julianday(settled_at)>=julianday(?))",(high,low)).fetchone()[0]},
               "futures":{"source_transition_counts":[{"key":list(k),"count":n} for k,n in future.most_common()],"scope":"TRANSITIONS_NOT_CONTINUOUS_READINESS",
                   "hold_counts":[{"key":list(k),"count":n} for k,n in future_holds.most_common()]},
               "fci":{"tick_counts":[{"key":list(k),"count":n} for k,n in ticks.most_common()],"active_start":sum(v!="REDEEMED" for v in before.values()),
               "active_end":sum(v!="REDEEMED" for v in after.values()),"cash_movement_count":len(movements),"net_cash_effect":num(cash)}}
        part(row,"independent_family_rca",independent_rca,3)
        out["days"].append(row)
    def guard():
        # Capture actual installed broker configuration without constructing a broker,
        # opening a provider session, initializing tables, or performing a candidate trade.
        from unittest.mock import patch
        import bv_paper_runtime as runtime
        from be_paper_engine import PaperBroker
        from bw_daily_risk import DailyRisk
        from bs_instrument_contracts import register_exact_time_sql
        from de_concurrent_risk_capacity_hf6 import emergency_position_guard
        with patch.object(runtime,"PaperBroker",lambda store,**kwargs:kwargs):
            params=runtime.broker_from_environment(None)
            scalable=runtime.broker_from_environment(None,risk_pct="0.0005")
        assert params["emergency_reference_risk_pct"]==scalable["emergency_reference_risk_pct"]
        def model(kwargs):
            stub=SimpleNamespace(store=None,risk_pct=Decimal(kwargs["risk_pct"]),emergency_reference_risk_pct=kwargs["emergency_reference_risk_pct"])
            stub.daily_risk=DailyRisk(stub,kwargs["daily_loss_pct"],soft_limit_pct=kwargs["daily_soft_stop_pct"])
            return stub
        b=model(params);s=model(scalable)
        cap,source=PaperBroker._emergency_position_cap(b)
        assert (cap,source)==PaperBroker._emergency_position_cap(s)
        assert emergency_position_guard(max(0,cap-1),emergency_cap=cap)=="" and emergency_position_guard(cap,emergency_cap=cap)=="EMERGENCY_POSITION_CAP"
        register_exact_time_sql(db)
        funds=PaperBroker._admission_fund_count(b,now,connection=db)
        spots=db.execute("SELECT count(*) FROM paper_positions WHERE status='OPEN'").fetchone()[0]
        futures=db.execute("SELECT count(*) FROM paper_future_positions WHERE status='ACTIVE'").fetchone()[0]
        fci_current=db.execute("SELECT count(*) FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED'").fetchone()[0]
        assert funds==fci_current
        total=spots+futures+funds
        return {"status":"OBSERVED","cap":cap,"cap_source":source,"reference_risk_fraction":num(params["emergency_reference_risk_pct"]),
            "daily_soft_limit_pct":num(b.daily_risk.soft_limit_pct),"global_same_for_strategy_risk_override":True,
            "current_spot_count":spots,"current_future_count":futures,"current_fci_count":funds,"global_count":total,
            "current_guard_result":emergency_position_guard(total,emergency_cap=cap) or "CAP_NOT_REACHED",
            "synthetic_boundary":{"at_cap_minus_one":"NOT_BLOCKED_BY_CAP","at_cap":"EMERGENCY_POSITION_CAP"},
            "scope":"INSTALLED_CAP_FUNCTION_AND_CURRENT_OPEN_LEDGER_COUNT_NOT_TRADE_ADMISSION_NOT_HISTORICAL_REPLAY"}
    if mode=="postdeploy":part(out,"installed_cap_guard",guard,8)
    else:out["installed_cap_guard"]={"status":"NOT_REQUESTED_BASELINE_DIAGNOSTIC","scope":"NEW_GUARD_NOT_INSTALLED_ON_BASELINE"}
    def latest_caucion():
        # Same root as installed FCI consumer and observer. An explicitly
        # configured root is authoritative; never search a legacy path.
        root=Path(os.getenv("POROTA_IOL_SHADOW_ROOT",database_path().parent.parent/"market"))
        path=root/"iol_family_reference_latest.json"
        basis="CONFIGURED_ROOT" if "POROTA_IOL_SHADOW_ROOT" in os.environ else "DATABASE_SIBLING_MARKET"
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as source:
            pre=os.fstat(source.fileno())
            assert stat.S_ISREG(pre.st_mode) and pre.st_nlink==1 and 0<pre.st_size<=8*1024*1024
            raw=source.read(pre.st_size+1)
            post=os.fstat(source.fileno())
            assert len(raw)==pre.st_size and (pre.st_ino,pre.st_mtime_ns,pre.st_size)==(post.st_ino,post.st_mtime_ns,post.st_size)
        payload=json.loads(raw)
        assert (payload["schema"],payload["source"],payload["decision_effect"])==("rc6-iol-family-reference-v1","IOL_REST","OBSERVE_ONLY")
        assert payload["real_money_authorized"] is False
        receipt=payload["caucion_observations"]["ARS"]
        assert receipt["currency"]=="ARS" and receipt["side"]=="COLOCADORA" and receipt["entry_authority"] is False
        terms=receipt["terms"];assert isinstance(terms,list) and len(terms)<=64
        from rc6_iol_market_gateway import _valid_repo_comparison
        sanitized=[]
        for r in terms:
            days=r["term_days"];assert type(days)is int and 1<=days<=366
            x={"term_days":days,"status":tag(r.get("status")),"checked_at":iso(r.get("checked_at")),"read_reason":tag(r.get("read_reason")),
               "book_reason":tag(r.get("book_reason")),"resolution":tag(r.get("first_level_resolution")),"bid":r.get("bid") if type(r.get("bid"))is bool else None,
               "ask":r.get("ask") if type(r.get("ask"))is bool else None}
            c=r.get("first_level_comparison")
            if c is not None:
                assert _valid_repo_comparison(c)
                x["comparison"]={k:c[k] for k in ("rows","bid_count","ask_count","bid_diff","ask_diff")}
            sanitized.append(x)
        stamp=iso(receipt["cycle_at"])
        return {"status":"OBSERVED","cycle_at":stamp,"session_date_art":datetime.fromisoformat(stamp).astimezone(tz).date().isoformat(),
                "source_status":tag(receipt.get("status")),"failure":tag(receipt.get("failure")),"terms":sanitized,
                "scope":"LATEST_OVERWRITABLE_CACHE_NOT_ALL_HISTORICAL_ATTEMPTS","entry_authority":False,"reference_path_basis":basis}
    part(out,"caucion_latest_per_tenor",latest_caucion,2)
    def fci_current():
        from rc6_fund_paper_runtime import validate_native_lifecycle
        rows=limited(db.execute("SELECT lifecycle_id,instrument,currency,state FROM paper_family_lifecycle WHERE family='FCI' LIMIT 257"),256)
        result=[]
        for key,symbol,currency,state in rows:
            native=validate_native_lifecycle(db,key,now)
            assert native["state"]==state and native["entry"]["symbol"]==symbol
            result.append({"ref":ident(key),"symbol":tag(symbol),"currency":tag(currency),"state":tag(state),"paid":num(native["paid"]),
               "realized":num(native["realized"]) if state=="REDEEMED" else None})
        return {"status":"OBSERVED","scope":"NATIVE_IMMUTABLE_PAPER_ACCOUNTING_NOT_EXTERNAL_BROKER","funds_by_state":[{"state":k[0],"currency":k[1],"count":v} for k,v in Counter((r["state"],r["currency"]) for r in result).items()]}
    part(out,"fci_current_accounting",fci_current,4)
    def runtime_health():
        from rc6_paper_admission_gate import paper_admission_check
        from co_market_sessions_hf6 import byma_paper_spot_phase
        def age(t):
            try:return round((now-datetime.fromisoformat(t)).total_seconds(),2)
            except (TypeError,ValueError):return None
        check=paper_admission_check(now=now)
        row=db.execute("SELECT process_state,session_state,ppi_auth,heartbeat_at,last_market_data_at FROM observer_state WHERE id=1").fetchone()
        state=dict(zip(("process","session","auth_field_legacy","heartbeat","market_data"),row))
        state.update(heartbeat_age_s=age(state["heartbeat"]),market_data_age_s=age(state["market_data"]))
        workers={}
        for table in ("paper_supervisor_state","paper_exit_reader_state","paper_runtime_state","intraday_scalping_worker_state","paper_caucion_cash_sweep_state","paper_notification_worker"):
            try:
                r=db.execute("SELECT heartbeat_at,state FROM "+table+" ORDER BY id DESC LIMIT 1").fetchone()
                workers[table]={"heartbeat":iso(r[0]),"age_s":age(r[0]),"state":tag(r[1])} if r else None
            except Exception as e:workers[table]={"status":"NO_VERIFICADO","error":type(e).__name__}
        health=[]
        for component,st,checked,last,source in limited(db.execute("SELECT component,state,checked_at,last_success_at,source FROM api_health LIMIT 129"),128):
            health.append({"component":tag(component),"state":tag(st),"checked_at":iso(checked),"age_s":age(checked),"last_success_at":iso(last)})
        return {"status":"OBSERVED","session_phase":byma_paper_spot_phase(now),"admission":{"allowed":check.allowed,"reason":tag(check.reason),"source":tag(check.source),"receipt_at":check.receipt_at.isoformat() if check.receipt_at else None,"t10_state":tag(check.t10_state)},"observer":state,"workers":workers,"api_health":health}
    part(out,"runtime_health",runtime_health,4)
    def cycle_latest():
        r=db.execute("SELECT started_at,finished_at,eligible_total,selected_count,successful_count,failed_count,duration_seconds,recommended_limit,CASE WHEN length(detail)<=1048576 THEN detail END FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1").fetchone()
        if not r:return {"status":"NO_VERIFICADO","reason":"NO_CYCLE"}
        raw=r[-1];payload=json.loads(raw[raw.index("{"):])
        c=payload.get("iol_capacity_cycle",{});scan=payload.get("paper_family_scan",{})
        def nums(obj,keys):
            return {k:obj.get(k) for k in keys if type(obj.get(k)) in (int,float,bool)}
        budget=c.get("budget",{});rate=c.get("rate_control",{})
        return {"status":"OBSERVED","start":iso(r[0]),"finish":iso(r[1]),"eligible":r[2],"selected":r[3],"successful":r[4],"failed":r[5],"duration_s":r[6],"recommended":r[7],
                "scan_sha":sha(scan.get("source_sha")),"scan_tree":sha(scan.get("source_tree")),"scan_hold":tag(scan.get("hold_reason")),
                "gateway":nums(c,("authenticated","subscribed","complete","wire_attempts","rate_limited_attempts")),
                "budget":{k:v for k,v in budget.items() if type(v) in (int,float,bool) and tag(k.upper())!="UNCLASSIFIED"},
                "rate":{k:v for k,v in rate.items() if type(v) in (int,float,bool) and tag(k.upper())!="UNCLASSIFIED"},
                "last_cycle_selected":scan.get("selected",{}),"last_cycle_reads":scan.get("reads_started",{}),"last_cycle_fresh":scan.get("fresh_pairs",{}),
                "last_cycle_eligible":scan.get("eligible",{}),"counts":nums(payload.get("observation_counts",{}),("selected","instruments_dispatched","identity_rejections","temporal_rejections","deferred_by_service_window","waiting_for_discovery_trade","stream_expired_before_rest","stream_recovered_before_rest"))}
    part(out,"latest_cycle",cycle_latest,3)
    def shadow():
        from cg_paper_workspace import artifact_root
        from rc6_shadow_runtime.persistence import read_live_selection
        from rc6_shadow_runtime.live_learning import read
        root=Path(os.getenv("POROTA_SHADOW_RUNTIME_ROOT",str(artifact_root(database_path())/"dynamic-shadow")))
        selection=read_live_selection(root,as_of=now)
        lab=read(root,now=now,selection=selection)
        return {"status":"OBSERVED","selection_state":tag(selection.get("state")),"reason":tag(selection.get("reason")),"last_attempt":iso(selection.get("last_attempt_at")),"last_success":iso(selection.get("last_success_at")),
                "learning":tag(lab.get("state")) or "NO_VERIFICADO","learning_as_of":iso(lab.get("report",{}).get("as_of"))}
    part(out,"shadow_live",shadow,4)
    deadline=clock.monotonic()+1
    assert db.total_changes==0 and db.in_transaction and tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    out["audit_section_status"]={k:v.get("status","NO_VERIFICADO") for k,v in out.items()
        if isinstance(v,dict) and "status" in v}
    out["audit_section_status"].update({k:v.get("status","NO_VERIFICADO") for k,v in out["days"][0].items()
        if isinstance(v,dict) and "status" in v})
    out["audit_scope_complete"]=all(v=="OBSERVED" for v in out["audit_section_status"].values())
    out["audit_scope_limit"]="BOUNDED_CURRENT_DAY_DECLARED_ACTIONS_AND_RECENT_CURRENT_RELEASE_SCANNER_NOT_FULL_UNIVERSE"
    print(json.dumps(out,allow_nan=False,separators=(",",":")))
'''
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
        assert (state["deployment_sha"],state["source_sha"],state["source_tree"],state["image_id"],state["health"]["orders_guard"],state["attempt"]) == (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED",ATTEMPT)
        assert (state["operating_mode"],state["execution_mode"],state["shadow_isolated"],state["real_orders_sent"])==("PRODUCTION_PAPER","SIMULATION",True,0)
    manager,verified,_=verified_host(ROOT,user)
    assert state==verified
    roles={}
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE
        roles[role]={"running":True,"health":ctr["State"].get("Health",{}).get("Status"),"restart_count":ctr.get("RestartCount"),"oom_killed":ctr["State"].get("OOMKilled")}
    assert database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",OBSERVER,SOURCE,TREE,INSTALLED,MODE,timeout=88)
    if result.returncode: raise ValueError("OBSERVER_READ_UNVERIFIED")
    output=json.loads(result.stdout)
    assert output["source_sha"]==SOURCE and output["source_tree"]==TREE and output["real_orders_sent"]==0 and output["query_only"] is True and output["phase"]==MODE
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    output.update(status="OBSERVED",deployment_sha=PRODUCT,image_id=IMAGE,host_mutations=0,provider_requests=0,read_only=True,roles=roles)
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
    for label,key in (("PRODUCT","deployment_sha"),("SOURCE","source_sha"),("TREE","source_tree"),("IMAGE","image_id"),("ATTEMPT","attempt")):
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
    print("DECISION_AUDIT",result.get("decisions_today",{}).get("status"),"AUDIT_SCOPE_COMPLETE",result.get("audit_scope_complete"))
    for d in result.get("days",[]):print("DAY",d["session_date_art"],"baseline_match",d.get("baseline_match"),"causal",d.get("causal_buy_gate",{}).get("status"))
    latest=result.get("caucion_latest_per_tenor",{}).get("status")
    print("CAUCION_LATEST_CACHE",latest)
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())
