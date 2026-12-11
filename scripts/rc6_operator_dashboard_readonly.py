#!/usr/bin/env python3
"""Bounded internal dashboard and connector audit; no provider or order calls."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
from types import SimpleNamespace
from zoneinfo import ZoneInfo

SCHEMA = "rc6.operator-dashboard-readonly.v1"
CPU_SHARES = {"observer": 1024, "dashboard": 512, "shadow": 256}
IOL_CREDENTIAL_MOUNT = "/run/secrets/rc6_iol_rest.env"
# Only internally authored symbolic guard names may reach the receipt.
ROOTLESS_SAFE_REASONS = frozenset({
    "ROOTLESS_SSH_IDENTITY_REQUIRED", "ROOTLESS_PRIVATE_HOME_UNVERIFIED",
    "ROOTLESS_RELEASE_CUSTODY", "ROOTLESS_CURRENT_CUSTODY",
    "ROOTLESS_CURRENT_OVERSIZE", "ROOTLESS_RECEIPT_DUPLICATE_KEY",
    "ROOTLESS_CURRENT_RELEASE_UNVERIFIED", "ROOTLESS_PRIVATE_SOCKET_UNVERIFIED",
    "ROOTLESS_DOCKER_READ_UNAVAILABLE", "ROOTLESS_DAEMON_CHANGED",
    "ROOTLESS_ROLE_ENV_UNVERIFIED", "ROOTLESS_ROLE_IDENTITY_CHANGED",
    "ROOTLESS_ROLE_ISOLATION_CHANGED", "ROOTLESS_ROLE_MOUNTS_CHANGED",
    "ROOTLESS_ROLE_TMPFS_CHANGED",
    "ROOTLESS_ROLE_PORTS_CHANGED", "ROOTLESS_CURRENT_CHANGED",
})
# Only immutable, internally authored HOLD symbols, never free text from
# SQLite. This list is duplicated in CHILD (which executes in the container);
# the host must independently check it before publishing any receipt.
CAUCION_HOLD_SAFE_CODES = frozenset({
    "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM", "OPERATOR_PAUSE_CLOCK_INVALID",
    "PAPER_PREOPEN_RECEIPT_UNSAFE", "PAPER_PREOPEN_RECEIPT_INVALID",
    "PAPER_PREOPEN_RECEIPT_CHANGED", "PAPER_PREOPEN_BUILD_IDENTITY_MISSING",
    "PAPER_V2_PREOPEN_ROOT_DIRECTORY_UNTRUSTED", "NO_GO_PAPER_SCALPING",
    "OBLIGATION_PROVENANCE_MISSING", "OBLIGATION_SNAPSHOT_SOURCE_MISSING",
    "OBLIGATION_SNAPSHOT_INCOMPLETE", "OBLIGATION_SNAPSHOT_AFTER_DEADLINE",
    "EXACT_FEE_OR_VERSIONED_PAPER_TARIFF_MISSING",
    "SELECTED_OFFER_NOT_UNIQUE_OR_FEE_BUDGET_MISMATCH",
    "NO_FREE_SETTLED_CASH_AFTER_RESERVE",
    "NO_VERIFIED_POSITIVE_NET_CAUCION_FITS_LIQUIDITY",
    "SCHEDULE_SOURCE_MISSING", "SCHEDULE_EVIDENCE_INVALID",
    "SCHEDULE_ORDER_INVALID", "CAUCION_ORDER_CUTOFF_REACHED",
    "SWEEP_WINDOW_NOT_OPEN", "CASH_SWEEP_REQUEST_ID_MISSING",
    "CAUCION_PAPER_FEE_AUTHORITY_MISSING", "CAUCION_LIVE_BOOK_MISSING",
    "CAUCION_LIVE_FILL_POLICY_MISSING",
})
PREOPEN_RECEIPT_STAT_CODES = frozenset({
    "PARENT_MISSING", "PARENT_UNTRUSTED", "FILE_MISSING",
    "FILE_METADATA_UNSAFE", "FILE_METADATA_MATCH", "NO_VERIFICADO",
})
ROUTES = (
    "/", "/en-vivo", "/en-vivo/oportunidades", "/trading",
    "/trading/scalping", "/universo", "/instrumentos", "/riesgo",
    "/analitica", "/sistema", "/sistema/integraciones",
    "/sistema/workers", "/sistema/scheduler",
)
EXTRA_ROUTES = (
    "/en-vivo/decisiones", "/en-vivo/posiciones", "/en-vivo/cierres", "/en-vivo/capacidad",
    "/en-vivo/workers", "/en-vivo/fuentes", "/trading/equity-spot", "/trading/renta-fija",
    "/trading/derivados", "/trading/cauciones", "/trading/tesoreria", "/universo/discovery", "/universo/tradeability",
    "/universo/coverage", "/universo/excluidos", "/universo/familias", "/instrumentos/ficha",
    "/instrumentos/contrato", "/instrumentos/mercado", "/instrumentos/evidencia", "/riesgo/exposicion",
    "/riesgo/limites", "/riesgo/posiciones", "/riesgo/liquidez", "/riesgo/pnl",
    "/riesgo/event-risk", "/analitica/senales", "/analitica/salidas", "/analitica/historico",
    "/analitica/experimentos", "/analitica/contrafactuales", "/analitica/anual", "/analitica/cierre-diario", "/analitica/reportes", "/sistema/salud",
    "/sistema/evidencia", "/sistema/backups", "/sistema/logs", "/sistema/configuracion",
)
POSTCLOSE_ROUTES = ROUTES + EXTRA_ROUTES

# Runs inside the existing dashboard container. Its token never leaves that
# container; only allowlisted route and provider-state facts reach Actions.
CHILD = r'''
import json, os, re, sqlite3, stat, time, urllib.error, urllib.request
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from urllib.parse import quote
from zoneinfo import ZoneInfo

routes = ("/", "/en-vivo", "/en-vivo/oportunidades", "/trading",
          "/trading/scalping", "/universo", "/instrumentos", "/riesgo",
          "/analitica", "/sistema", "/sistema/integraciones",
          "/sistema/workers", "/sistema/scheduler")
extra_routes = (
    "/en-vivo/decisiones", "/en-vivo/posiciones", "/en-vivo/cierres", "/en-vivo/capacidad",
    "/en-vivo/workers", "/en-vivo/fuentes", "/trading/equity-spot", "/trading/renta-fija",
    "/trading/derivados", "/trading/cauciones", "/trading/tesoreria", "/universo/discovery", "/universo/tradeability",
    "/universo/coverage", "/universo/excluidos", "/universo/familias", "/instrumentos/ficha",
    "/instrumentos/contrato", "/instrumentos/mercado", "/instrumentos/evidencia", "/riesgo/exposicion",
    "/riesgo/limites", "/riesgo/posiciones", "/riesgo/liquidez", "/riesgo/pnl",
    "/riesgo/event-risk", "/analitica/senales", "/analitica/salidas", "/analitica/historico",
    "/analitica/experimentos", "/analitica/contrafactuales", "/analitica/anual", "/analitica/cierre-diario", "/analitica/reportes", "/sistema/salud",
    "/sistema/evidencia", "/sistema/backups", "/sistema/logs", "/sistema/configuracion")
local = datetime.now(timezone.utc).astimezone(ZoneInfo("America/Argentina/Buenos_Aires"))
postclose = local.hour * 60 + local.minute >= 17 * 60 + 15
if postclose: routes += extra_routes
def in_art_day(value):
 try:
  stamp=datetime.fromisoformat(str(value).replace("Z","+00:00"))
  return bool(stamp.tzinfo and stamp.astimezone(local.tzinfo).date()==local.date())
 except (TypeError,ValueError): return False
def age(value):
 try:
  stamp=datetime.fromisoformat(str(value).replace("Z","+00:00"))
  seconds=(datetime.now(timezone.utc)-stamp).total_seconds()
  return int(seconds) if stamp.tzinfo and 0<=seconds<=365*86400 else None
 except (TypeError,ValueError): return None
# Match the host-side allowlist without importing a module from the release.
caucion_hold_safe_codes = {
 "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM", "OPERATOR_PAUSE_CLOCK_INVALID",
 "PAPER_PREOPEN_RECEIPT_UNSAFE", "PAPER_PREOPEN_RECEIPT_INVALID",
 "PAPER_PREOPEN_RECEIPT_CHANGED", "PAPER_PREOPEN_BUILD_IDENTITY_MISSING",
 "PAPER_V2_PREOPEN_ROOT_DIRECTORY_UNTRUSTED", "NO_GO_PAPER_SCALPING",
 "OBLIGATION_PROVENANCE_MISSING", "OBLIGATION_SNAPSHOT_SOURCE_MISSING",
 "OBLIGATION_SNAPSHOT_INCOMPLETE", "OBLIGATION_SNAPSHOT_AFTER_DEADLINE",
 "EXACT_FEE_OR_VERSIONED_PAPER_TARIFF_MISSING",
 "SELECTED_OFFER_NOT_UNIQUE_OR_FEE_BUDGET_MISMATCH",
 "NO_FREE_SETTLED_CASH_AFTER_RESERVE",
 "NO_VERIFIED_POSITIVE_NET_CAUCION_FITS_LIQUIDITY",
 "SCHEDULE_SOURCE_MISSING", "SCHEDULE_EVIDENCE_INVALID",
 "SCHEDULE_ORDER_INVALID", "CAUCION_ORDER_CUTOFF_REACHED",
 "SWEEP_WINDOW_NOT_OPEN", "CASH_SWEEP_REQUEST_ID_MISSING",
 "CAUCION_PAPER_FEE_AUTHORITY_MISSING", "CAUCION_LIVE_BOOK_MISSING",
 "CAUCION_LIVE_FILL_POLICY_MISSING",
}
class VisibleGaps(HTMLParser):
 def __init__(self):
  super().__init__(); self.hidden=0; self.count=0; self.statuses={}
 def handle_starttag(self, tag, attrs):
  if tag in {"script","style"}: self.hidden+=1
  for name,value in attrs:
   if name=='data-status' and value in {'NO_VERIFICADO','STALE','FRESH','BLOCKED','ERROR','RUNNING','DEGRADED','WAITING_MARKET','WAITING_WINDOW','NO_READY','RUNTIME_READY','COMMITTED_COHERENT_SHADOW','NO_VERIFICADO_AWAITING_RECONCILIATION','SHADOW_OBSERVING','FAIL_CLOSED','NO_OPERATIVO','OPERATIVO','AVAILABLE','UNAVAILABLE','READY','HOLD','WAITING','SAMPLED','PARTIAL','CONFLICT','HISTORY_STALE','HISTORY_GAPS','HISTORY_FUTURE_SESSION','HISTORY_CALENDAR_UNVERIFIED'}:
    self.statuses[value]=min(1000,self.statuses.get(value,0)+1)
 def handle_endtag(self, tag):
  if tag in {"script","style"}: self.hidden=max(0,self.hidden-1)
 def handle_data(self, data):
  if not self.hidden: self.count=min(1000,self.count+data.count("NO_VERIFICADO"))
result = {"schema":"rc6.operator-dashboard-readonly.v1", "read_only":True,
          "audit_scope":"POSTCLOSE_ALL" if postclose else "MARKET_CRITICAL",
          "routes":[], "sources":[], "source_status":"NO_VERIFICADO",
          "source_sync":[], "source_sync_status":"NO_VERIFICADO",
          "history_cutoff_repair":"NO_VERIFICADO"}
# Audit-time metadata in the namespace sharing the exact verified operator
# bind mount with the observer. No receipt contents, paths or raw stat escape.
result["preopen_receipt_stat"] = "NO_VERIFICADO"
try:
 parent = os.lstat("/app/operator")
 if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or
     parent.st_mode & 0o022):
  result["preopen_receipt_stat"] = "PARENT_UNTRUSTED"
 else:
  try:
   entry = os.lstat("/app/operator/paper-preopen-v2.json")
   result["preopen_receipt_stat"] = (
      "FILE_METADATA_MATCH" if stat.S_ISREG(entry.st_mode) and
      entry.st_nlink == 1 and 0 < entry.st_size <= 4096 and
      entry.st_uid == 0 and not (entry.st_mode & 0o022)
      else "FILE_METADATA_UNSAFE")
  except FileNotFoundError:
   result["preopen_receipt_stat"] = "FILE_MISSING"
  except OSError:
   pass
except FileNotFoundError:
 result["preopen_receipt_stat"] = "PARENT_MISSING"
except OSError:
 pass
token = os.getenv("DASHBOARD_ACCESS_TOKEN", "")
if token:
 for path in routes:
  entry={"path":path, "http":None, "nav":False, "content":False}
  started=time.monotonic()
  try:
   req=urllib.request.Request("http://127.0.0.1:8000"+path,
       headers={"Authorization":"Bearer "+token, "Cache-Control":"no-cache"})
   with urllib.request.urlopen(req,timeout=2 if postclose else 6) as response:
    raw=response.read(524289); entry["http"]=response.status
    duration=re.search(r"projection;dur=([0-9]+(?:\.[0-9]+)?)",response.headers.get("Server-Timing",""))
    if duration: entry["projection_ms"]=min(60000,round(float(duration.group(1))))
    queries=response.headers.get("X-Porota-Read-Queries","")
    if queries.isdecimal(): entry["read_queries"]=min(1000,int(queries))
   if len(raw)>524288: entry["error"]="BODY_LIMIT"
   else:
    html=raw.decode("utf-8","replace")
    entry["nav"]="id='porota-canonical-nav'" in html or 'id="porota-canonical-nav"' in html
    entry["content"]="id='terminal-content'" in html or 'id="terminal-content"' in html
    gaps=VisibleGaps(); gaps.feed(html); entry["unverified_mentions"]=gaps.count
    entry['visible_status_counts']=gaps.statuses
    if path=="/": entry["attention"]="Atención ahora" in html
  except urllib.error.HTTPError as exc: entry["http"]=exc.code
  except (OSError,ValueError): entry["error"]="HTTP_UNAVAILABLE"
  finally:
   entry["elapsed_ms"]=min(60000,round((time.monotonic()-started)*1000))
   entry["slow_2s"]=entry["elapsed_ms"]>2000
  result["routes"].append(entry)
else: result["dashboard_status"]="AUTH_NOT_CONFIGURED"

try:
 db="/app/data/paper_v17/observer_v17.db"
 with sqlite3.connect("file:"+quote(db,safe="/")+"?mode=ro",uri=True,timeout=.2) as conn:
  conn.execute("PRAGMA query_only=ON")
  rows=conn.execute("SELECT component,state,checked_at,last_success_at FROM api_health "
      "WHERE component LIKE 'PPI%' OR component LIKE 'IOL%' OR component LIKE 'BYMA%' "
      "OR component LIKE 'A3%' OR component LIKE 'ROFEX%' OR component LIKE 'GEMINI%' "
      "ORDER BY component LIMIT 81").fetchall()
  result["source_truncated"]=len(rows)>80
  for component,state,checked,success in rows[:80]:
   if not isinstance(component,str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_:/.-]{0,63}",component): continue
   safe=state if isinstance(state,str) and re.fullmatch(r"[A-Za-z0-9_:-]{1,40}",state) else "NO_VERIFICADO"
   result["sources"].append({"component":component,"state":safe,
       "checked_age_seconds":age(checked),"last_success_age_seconds":age(success)})
  result["source_status"]=("TRUNCATED" if result["source_truncated"] else
      "BOUNDED" if result["sources"] else "EMPTY")
  try:
   sync=conn.execute("SELECT source,status,last_attempt_at,last_success_at FROM source_sync "
       "WHERE source IN ('PPI_PRODUCTION_HISTORY','PPI_PRODUCTION_CATALOG') "
       "OR source LIKE 'IOL%' ORDER BY source LIMIT 11").fetchall()
   for name,state,attempt,success in sync[:10]:
    if not isinstance(name,str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_:/.-]{0,63}",name): continue
    safe=state if isinstance(state,str) and re.fullmatch(r"[A-Za-z0-9_:-]{1,40}",state) else "NO_VERIFICADO"
    result["source_sync"].append({"source":name,"state":safe,
        "last_attempt_age_seconds":age(attempt),"last_success_age_seconds":age(success)})
   result["source_sync_status"]="TRUNCATED" if len(sync)>10 else "BOUNDED" if sync else "EMPTY"
  except sqlite3.Error: result["source_sync_status"]="SQLITE_UNAVAILABLE"
except sqlite3.Error: result["source_status"]="SQLITE_UNAVAILABLE"

# Recent factual PAPER equity exits, grouped without symbols, amounts or row
# content. This diagnoses whether EOD dominates STOP/TARGET/MAX_HOLD; it does
# not infer that a trigger fired from the presence of its policy in source.
result["equity_exits"]={"status":"NO_VERIFICADO","sampled":0,"truncated":False,"reasons":{}}
try:
 with sqlite3.connect("file:"+quote(db,safe="/")+"?mode=ro",uri=True,timeout=.2) as exits:
  exits.execute("PRAGMA query_only=ON")
  started=time.monotonic()
  exits.set_progress_handler(lambda: int(time.monotonic()-started>2),1000)
  rows=exits.execute("SELECT close_reason FROM paper_positions "
      "WHERE status='CLOSED' AND asset_class='ACCIONES' "
      "ORDER BY closed_at DESC LIMIT 1001").fetchall()
  exits.set_progress_handler(None,0)
  allowed={"EOD_PAPER","MAX_HOLD_PAPER","SCALPING_MAX_HOLD_PAPER",
           "STOP_PAPER","TAKE_PROFIT_PAPER"}
  reasons={}
  for (reason,) in rows[:1000]:
   safe=reason if reason in allowed else "OTHER_OR_MISSING"
   reasons[safe]=reasons.get(safe,0)+1
  result["equity_exits"]={"status":"TRUNCATED" if len(rows)>1000 else
      "BOUNDED" if rows else "EMPTY","sampled":min(len(rows),1000),
      "truncated":len(rows)>1000,"reasons":reasons}
except sqlite3.Error:
 result["equity_exits"]["status"]="SQLITE_UNAVAILABLE"

# Today's ART PAPER ledger is distinct from cumulative exit reasons. Export
# bounded aggregates only, including the denominator and unclassified closes.
result["paper_today"]={"status":"NO_VERIFICADO"}
try:
 with sqlite3.connect("file:"+quote(db,safe="/")+"?mode=ro",uri=True,timeout=.2) as ledger:
  ledger.execute("PRAGMA query_only=ON")
  started=time.monotonic()
  ledger.set_progress_handler(lambda: int(time.monotonic()-started>2),1000)
  day=local.replace(hour=0,minute=0,second=0,microsecond=0).isoformat()
  rows=ledger.execute("SELECT status,asset_class,opened_at,closed_at,close_reason,net_pnl "
      "FROM paper_positions WHERE julianday(opened_at)>=julianday(?) "
      "OR julianday(closed_at)>=julianday(?) LIMIT 1001",(day,day)).fetchall()
  ledger.set_progress_handler(None,0)
  summary={"status":"TRUNCATED" if len(rows)>1000 else "BOUNDED",
           "art_date":local.date().isoformat(),"sampled":min(len(rows),1000),
           "truncated":len(rows)>1000,"opened_today":0,"closed_today":0,
           "wins_today":0,"invalid_net_pnl":0,
           "families_closed":{},"equity_close_reasons_today":{}}
  allowed_families={"ACCIONES","BONOS","LETRAS","CEDEARS","ON","FCI","OPCIONES","FUTUROS","CAUCIONES"}
  allowed_reasons={"EOD_PAPER","STOP_PAPER","TAKE_PROFIT_PAPER","MAX_HOLD_PAPER","SCALPING_MAX_HOLD_PAPER"}
  for state,family,opened,closed,reason,pnl in rows[:1000]:
   if in_art_day(opened): summary["opened_today"]+=1
   if state!="CLOSED" or not in_art_day(closed): continue
   summary["closed_today"]+=1
   safe=family if family in allowed_families else "OTHER_OR_MISSING"
   summary["families_closed"][safe]=summary["families_closed"].get(safe,0)+1
   if family=="ACCIONES":
    safe_reason=reason if reason in allowed_reasons else "OTHER_OR_MISSING"
    counts=summary["equity_close_reasons_today"]
    counts[safe_reason]=counts.get(safe_reason,0)+1
   try:
    amount=Decimal(str(pnl))
    if not amount.is_finite(): raise InvalidOperation
    summary["wins_today"]+=amount>0
   except (InvalidOperation,TypeError,ValueError): summary["invalid_net_pnl"]+=1
  result["paper_today"]=summary
except sqlite3.Error: result["paper_today"]["status"]="SQLITE_UNAVAILABLE"

# A worker heartbeat can refer to yesterday's idempotent allocation. Report
# the latest persisted attempt separately from its current heartbeat.
result["caucion_attempt"]={"status":"NO_VERIFICADO"}
try:
 with sqlite3.connect("file:"+quote(db,safe="/")+"?mode=ro",uri=True,timeout=.2) as cash:
  cash.execute("PRAGMA query_only=ON")
  rows=cash.execute("SELECT evaluated_at,decision_json,paper_id FROM paper_caucion_allocations "
                    "ORDER BY evaluated_at DESC LIMIT 11").fetchall()
  latest=rows[0] if rows else None
  decision=json.loads(latest[1]) if latest else {}
  observed=decision.get("status") if isinstance(decision,dict) else None
  allowed={"PLACED_SIMULATED","HOLD","SKIPPED","BLOCKED"}
  result["caucion_attempt"]={"status":"TRUNCATED" if len(rows)>10 else "BOUNDED" if rows else "EMPTY",
      "sampled":min(len(rows),10),"latest_age_seconds":age(latest[0]) if latest else None,
      "latest_today":bool(latest and in_art_day(latest[0])),
      "latest_result":observed if observed in allowed else "OTHER_OR_MISSING",
      "has_paper_id":bool(latest and latest[2]),
      "today_attempts":sum(in_art_day(r[0]) for r in rows[:10])}
  try:
   worker=cash.execute("SELECT evaluated_at,status,code FROM paper_caucion_cash_sweep_attempts "
                       "ORDER BY evaluated_at DESC LIMIT 11").fetchall()
   actual=worker[0] if worker else None
   current_hold=bool(actual and in_art_day(actual[0]) and actual[1]=="HOLD")
   raw_code=actual[2] if current_hold else None
   result["caucion_attempt"].update(worker_status="TRUNCATED" if len(worker)>10 else "BOUNDED" if worker else "EMPTY",
       worker_attempts_today=sum(in_art_day(r[0]) for r in worker[:10]),
       worker_latest_today=bool(actual and in_art_day(actual[0])),
       worker_latest_age_seconds=age(actual[0]) if actual else None,
       worker_latest_result=actual[1] if actual and actual[1] in allowed else "OTHER_OR_MISSING",
       worker_latest_code=(raw_code if isinstance(raw_code,str) and raw_code in caucion_hold_safe_codes
                           else "OTHER_OR_UNVERIFIED") if current_hold else "NO_VERIFICADO")
  except sqlite3.Error: result["caucion_attempt"]["worker_status"]="SQLITE_UNAVAILABLE"
except (sqlite3.Error,ValueError,TypeError): result["caucion_attempt"]["status"]="SQLITE_UNAVAILABLE"

# The history writer deliberately waits for the one-time cutoff repair. Read
# that gate separately; an old api_health row alone cannot establish its RCA.
try:
 hist=os.getenv("HIST_DB_PATH") or os.path.join(os.getenv("DATA_DIR","/app/data"),"market_history.db")
 with sqlite3.connect("file:"+quote(os.path.abspath(hist),safe="/")+"?mode=ro",uri=True,timeout=.2) as h:
  h.execute("PRAGMA query_only=ON")
  exists=h.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
      "AND name='rc6_history_cutoff_repair_runs'").fetchone()
  if not exists: result["history_cutoff_repair"]="MISSING_TABLE"
  else:
   row=h.execute("SELECT state FROM rc6_history_cutoff_repair_runs "
       "WHERE cutoff='2026-09-21'").fetchone()
   result["history_cutoff_repair"]=("MISSING_ROW" if not row else
       "COMPLETE" if str(row[0]).upper()=="COMPLETE" else "INCOMPLETE")
except (sqlite3.Error,OSError): result["history_cutoff_repair"]="SQLITE_UNAVAILABLE"

# Exercise the same read-only projection methods as the slow pages. No rows,
# SQL text, paths or exception details are exported; each SQLite stage has a
# five-second progress deadline to protect the observer on a small host.
try:
 from rc6_trader_dashboard.projection import Projection, Store
 result["profile"]=[]
 result["balance_queries"]=[]
 with Store(db) as store:
  if store.connection is None: raise RuntimeError("STORE_UNAVAILABLE")
  projection=Projection(store)
  result['identity_clocks']={'status':'UNAVAILABLE','rows':[]}
  if hasattr(projection,'market_freshness_cohort'):
   cohort=projection.market_freshness_cohort()
   result['identity_clocks']={'status':'BOUNDED' if cohort.rows else 'NO_VERIFICADO',
       'rows':[{k:r.get(k) for k in ('symbol','family','market','currency','settlement',
         'book_freshness','trade_freshness','receipt_freshness','book_at','trade_at','received_at')}
         for r in cohort.rows[:10]]}
  stages=(("counts",lambda:projection.counts()),
          ("positions",lambda:projection.positions(limit=5)),
          ("balances",lambda:projection.balances()),
          ("risk",lambda:projection.risk()),
          ("performance_today",lambda:projection.performance(today=True)))
  for name,fn in stages:
   started=time.monotonic(); before=len(store.errors); query_before=store.query_count
   original_query=store.query
   if name=="balances":
    def traced_query(sql,params=()):
     label=("LATEST_EQUITY" if "FROM paper_equity_by_currency e JOIN" in sql else
            "VALUATION_COUNT" if 'COUNT(*) n FROM "paper_valuation_quality"' in sql else
            "VALUATION_ROWS" if 'FROM "paper_valuation_quality"' in sql else
            "EQUITY_SCHEMA" if 'table_info("paper_equity_by_currency")' in sql else
            "VALUATION_SCHEMA" if 'table_info("paper_valuation_quality")' in sql else "OTHER")
     q_started=time.monotonic(); q_before=len(store.errors)
     try: return original_query(sql,params)
     finally:
      result["balance_queries"].append({"stage":label,
          "elapsed_ms":min(60000,round((time.monotonic()-q_started)*1000)),
          "state":"READ_ERROR" if len(store.errors)>q_before else "READ_OK"})
    store.query=traced_query
   store.connection.set_progress_handler(lambda: int(time.monotonic()-started>5),1000)
   try: fn()
   except Exception: store.errors.append("PROFILE_UNAVAILABLE")
   finally:
    store.query=original_query
    store.connection.set_progress_handler(None,0)
   result["profile"].append({"stage":name,"elapsed_ms":min(60000,round((time.monotonic()-started)*1000)),
       "read_queries":store.query_count-query_before,
       "state":"READ_ERROR" if len(store.errors)>before else "READ_OK"})
 result["profile_status"]="BOUNDED"
except Exception: result["profile_status"]="UNAVAILABLE"
print(json.dumps(result,sort_keys=True,separators=(",",":")))
'''


def _unique_json_pairs(rows):
    result = {}
    for key, value in rows:
        if key in result:
            raise ValueError("ROOTLESS_RECEIPT_DUPLICATE_KEY")
        result[key] = value
    return result


def _observe_rootless_t10(home, uid, source_sha, *, now=None):
    """Read the existing private T−10 receipt without issuing PAPER authority."""
    now = now or datetime.now(ZoneInfo("America/Argentina/Buenos_Aires"))
    result = {"status": "NO_VERIFICADO", "reason": "T10_RECEIPT_UNSAFE",
              "active_source_sha": source_sha, "observed_at_ar": now.isoformat(timespec="seconds"),
              "entry_authority": False}
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        with ExitStack() as files:
            parent = os.open(home, flags)
            files.callback(os.close, parent)
            for part in (None, ".config", "porota-rc6", "operator"):
                if part is not None:
                    parent = os.open(part, flags, dir_fd=parent)
                    files.callback(os.close, parent)
                meta = os.fstat(parent)
                if (meta.st_uid != uid or meta.st_mode & 0o022 or
                        (part == "operator" and stat.S_IMODE(meta.st_mode) != 0o700)):
                    return result
            name = "paper-preopen-v2.json"
            file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOATIME
            receipt = os.open(name, file_flags, dir_fd=parent)
            files.callback(os.close, receipt)
            meta = os.fstat(receipt)
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != uid or meta.st_nlink != 1 or
                    stat.S_IMODE(meta.st_mode) != 0o600 or not 0 < meta.st_size <= 4096):
                return result
            raw = os.read(receipt, 4097)
            after = os.stat(name, dir_fd=parent, follow_symlinks=False)
            before_identity = (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)
            after_identity = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
            if len(raw) != meta.st_size or before_identity != after_identity:
                return {**result, "reason": "T10_RECEIPT_CHANGED"}
    except FileNotFoundError:
        return {**result, "reason": "T10_RECEIPT_MISSING"}
    except OSError:
        return result

    try:
        gate = json.loads(raw, object_pairs_hook=_unique_json_pairs)
        if (not isinstance(gate, dict) or gate.get("schema") != "RC6_PAPER_PREOPEN_GATE_V2"
                or gate.get("status") not in ("GO_PAPER_SCALPING", "NO_GO_PAPER_SCALPING")):
            raise ValueError("T10_RECEIPT_SCHEMA")
        issued = datetime.fromisoformat(gate["issued_at_ar"])
    except (KeyError, TypeError, ValueError):
        return {**result, "reason": "T10_RECEIPT_INVALID"}
    observed = {**result, "receipt_sha256": hashlib.sha256(raw).hexdigest(),
                "issued_at_ar": issued.isoformat(timespec="seconds")}
    if (issued.utcoffset() != now.utcoffset() or issued > now or
            issued.date() != now.date() or gate.get("trade_day_ar") != now.date().isoformat()
            or gate.get("phase") != "T_MINUS_10" or not 620 <= issued.hour * 60 + issued.minute < 630):
        return {**observed, "reason": "T10_RECEIPT_WRONG_SESSION"}
    if gate.get("candidate_sha") != source_sha:
        return {**observed, "reason": "T10_RECEIPT_RELEASE_MISMATCH"}
    gate_reason = gate.get("reason")
    if gate_reason not in ("PREOPEN_GREEN_RELEASE_PAPER_ZERO", "PREOPEN_OR_RELEASE_NOT_GREEN",
                            "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM"):
        gate_reason = "NO_VERIFICADO"
    return {**observed, "status": gate["status"], "reason": gate_reason}


def _rootless_context(*, runner=subprocess.run):
    """Bind to the two exact current private CIDs without a product helper.

    The streamed main script cannot assume helper functions in a separately
    deployed product release. Read its protected current receipt and compare
    the current image/source/tree against both Docker container descriptors.
    """
    uid = os.getuid()
    account = pwd.getpwuid(uid)
    if (uid != 1000 or os.geteuid() != uid or account.pw_uid != uid or
            account.pw_name != "porotaadmin"):
        raise ValueError("ROOTLESS_SSH_IDENTITY_REQUIRED")
    home = Path(account.pw_dir)
    state = home / ".local/state/porota-rc6"
    if (not home.is_absolute() or ".." in home.parts or
            any(parent.is_symlink() for parent in home.parents)):
        raise ValueError("ROOTLESS_PRIVATE_HOME_UNVERIFIED")
    private_home = False
    private_local = False
    local_owned_by_operator = False
    for directory in (home, home / ".local", home / ".local/state", state):
        meta = directory.lstat()
        mode = stat.S_IMODE(meta.st_mode)
        if directory == home:
            private_home = (meta.st_uid == uid and stat.S_ISDIR(meta.st_mode)
                            and not mode & 0o077)
        elif directory == home / ".local":
            local_owned_by_operator = meta.st_uid == uid
            private_local = (local_owned_by_operator and stat.S_ISDIR(meta.st_mode)
                             and not mode & 0o077)
        allowed_owner = (meta.st_uid == uid if directory in (home, state)
                         else meta.st_uid in (0, uid))
        # Same narrow rootless custody contract as Market Watch: UID1000's
        # group-writable LOCAL_STATE cannot be traversed by other UIDs when
        # HOME or LOCAL is fully private; HOME and LOCAL remain non-writable
        # by third parties, preventing replacement of the private ancestor.
        private_state_parent = (directory == home / ".local/state" and
                                meta.st_uid == uid and (private_home or private_local) and
                                local_owned_by_operator and not mode & 0o002)
        forbidden_writes = 0o077 if directory == state else (0o002 if private_state_parent else 0o022)
        if (directory.is_symlink() or not stat.S_ISDIR(meta.st_mode) or not allowed_owner or
                mode & forbidden_writes):
            raise ValueError("ROOTLESS_RELEASE_CUSTODY")
    path = state / "current.json"

    def decode(raw):
        return json.loads(raw, object_pairs_hook=_unique_json_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError("NONFINITE_JSON")))

    def read_current():
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        try:
            meta = os.fstat(fd)
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != uid or
                    meta.st_nlink != 1 or stat.S_IMODE(meta.st_mode) & 0o077 or
                    meta.st_size > 131072):
                raise ValueError("ROOTLESS_CURRENT_CUSTODY")
            raw = os.read(fd, 131073)
            if len(raw) != meta.st_size:
                raise ValueError("ROOTLESS_CURRENT_OVERSIZE")
            return raw
        finally:
            os.close(fd)

    original = read_current()
    current = decode(original)
    if not isinstance(current, dict):
        raise ValueError("ROOTLESS_CURRENT_RELEASE_UNVERIFIED")
    sha, tree, image, attempt = (current.get(key) for key in
                                 ("source_sha", "source_tree", "image_id", "attempt"))
    isolated = current.get("shadow_isolated", False)
    provider = current.get("market_provider", "PPI")
    expected_roles = ("observer", "dashboard", "shadow") if isolated is True else ("observer", "dashboard")
    roles = current.get("roles")
    if (current.get("schema") != "porota.rootless.deploy.v1" or
            current.get("state") != "VALIDADO_RUNTIME" or current.get("phase") != "COMPLETE" or
            current.get("operating_mode") != "PRODUCTION_PAPER" or
            current.get("execution_mode") != "SIMULATION" or
            type(isolated) is not bool or provider not in ("PPI", "IOL_REST") or
            type(current.get("real_orders_sent")) is not int or current["real_orders_sent"] != 0 or
            (current.get("health") or {}).get("orders_guard") != "BLOCKED" or
            not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha) or
            not isinstance(tree, str) or not re.fullmatch(r"[0-9a-f]{40}", tree) or
            not isinstance(image, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image) or
            not isinstance(attempt, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", attempt) or
            not isinstance(roles, dict) or set(roles) != set(expected_roles) or
            any(not isinstance(cid, str) or not re.fullmatch(r"[0-9a-f]{64}", cid)
                for cid in roles.values()) or len(set(roles.values())) != len(expected_roles)):
        raise ValueError("ROOTLESS_CURRENT_RELEASE_UNVERIFIED")

    socket = Path(f"/run/user/{uid}/porota-rc6-docker.sock")
    runtime = socket.parent.lstat()
    endpoint = socket.lstat()
    if (not stat.S_ISDIR(runtime.st_mode) or runtime.st_uid != uid or
            stat.S_IMODE(runtime.st_mode) != 0o700 or socket.is_symlink() or
            not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_uid != uid or
            stat.S_IMODE(endpoint.st_mode) & 0o007):
        raise ValueError("ROOTLESS_PRIVATE_SOCKET_UNVERIFIED")
    def environment():
        return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C",
                "HOME": str(home), "USER": account.pw_name, "LOGNAME": account.pw_name,
                "XDG_RUNTIME_DIR": str(socket.parent),
                "DOCKER_CONFIG": str(home / ".config/porota-rc6/client"),
                "DOCKER_CLI_HINTS": "false", "COMPOSE_DISABLE_ENV_FILE": "1"}
    identity = SimpleNamespace(socket=socket, environment=environment)

    def docker_json(*arguments):
        command = ("/usr/bin/docker", "--host", f"unix://{socket}", *arguments)
        value = runner(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       text=True, check=False, timeout=8, env=environment(), cwd="/")
        if value.returncode != 0 or not isinstance(value.stdout, str) or len(value.stdout) > 262144:
            raise ValueError("ROOTLESS_DOCKER_READ_UNAVAILABLE")
        return decode(value.stdout)

    info = docker_json("info", "--format", "{{json .}}")
    if (not isinstance(info, dict) or
            not isinstance(info.get("SecurityOptions"), list) or
            "name=rootless" not in info["SecurityOptions"] or
            str(info.get("CgroupVersion")) != "2" or info.get("CgroupDriver") != "systemd" or
            info.get("DockerRootDir") != str(home / ".local/share/porota-rc6/docker") or
            not current.get("daemon_id") or info.get("ID") != current["daemon_id"]):
        raise ValueError("ROOTLESS_DAEMON_CHANGED")
    for role in expected_roles:
        values = docker_json("container", "inspect", roles[role])
        if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
            raise ValueError("ROOTLESS_ROLE_IDENTITY_CHANGED")
        item = values[0]
        config = item.get("Config") if isinstance(item.get("Config"), dict) else {}
        labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
        # Product parse_env checks ALL keys, not just the SHA/PAPER allowlist.
        # Never emit this dictionary: Docker env can contain credentials.
        env = config.get("Env")
        if (not isinstance(env, list) or len(env) > 1024 or
                any(not isinstance(line, str) for line in env)):
            raise ValueError("ROOTLESS_ROLE_ENV_UNVERIFIED")
        raw_env = "\n".join(env)
        if any(ord(char) < 32 and char not in "\n\r\t" for char in raw_env):
            raise ValueError("ROOTLESS_ROLE_ENV_UNVERIFIED")
        parsed_env = {}
        for line in raw_env.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.partition("=")
            if (not separator or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or
                    key in parsed_env):
                raise ValueError("ROOTLESS_ROLE_ENV_UNVERIFIED")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            parsed_env[key] = value
        def source_value(key):
            return parsed_env.get(key)
        state_row = item.get("State") if isinstance(item.get("State"), dict) else {}
        iol_observer = provider == "IOL_REST" and role == "observer"
        command = ["python", "o_dashboard.py" if role == "dashboard" else "bv_paper_runtime.py"]
        if role == "shadow":
            command.append("--dynamic-shadow-worker")
        if (item.get("Id") != roles[role] or
                item.get("Name") != f"/porota-rc6-{role}-{attempt}" or
                item.get("Image") != image or config.get("Image") != image or
                labels.get("io.porota.project") != "rc6" or
                labels.get("io.porota.role") != role or labels.get("io.porota.attempt") != attempt or
                source_value("POROTA_BUILD_SHA") != sha or
                source_value("POROTA_CANDIDATE_TREE_SHA") != tree or
                source_value("PAPER_V17_DB_PATH") != "/app/data/paper_v17/observer_v17.db" or
                source_value("DASHBOARD_OPERATION_MODE") != "PRODUCTION_PAPER" or
                source_value("EXECUTION_MODE") != "SIMULATION" or
                source_value("REAL_ORDER_CAPABILITY") != "BLOCKED" or
                parsed_env.get("POROTA_RC6_MARKET_PROVIDER", "PPI") != provider or
                source_value("POROTA_RC6_SHADOW_ISOLATED") != ("1" if isolated and role == "observer" else None) or
                source_value("POROTA_IOL_REST_CONFIG") != (IOL_CREDENTIAL_MOUNT if iol_observer else None) or
                (provider == "IOL_REST" and {"IOL_USERNAME", "IOL_PASSWORD"}.intersection(parsed_env)) or
                (role == "shadow" and any(key.startswith(("IOL_", "TELEGRAM_", "DASHBOARD_ACCESS_",
                                                          "SESSION_", "COOKIE_")) for key in parsed_env)) or
                config.get("User") != "0:0" or config.get("WorkingDir") != "/app" or
                config.get("Entrypoint") not in (None, []) or
                config.get("Cmd") != command or
                state_row.get("Status") != "running" or state_row.get("Running") is not True or
                state_row.get("OOMKilled") is not False):
            raise ValueError("ROOTLESS_ROLE_IDENTITY_CHANGED")
        # Mirror product porota_rootless_host.py::validate_container: a
        # matching CID/image/source is insufficient if PAPER isolation drifts.
        host = item.get("HostConfig") if isinstance(item.get("HostConfig"), dict) else {}
        security = host.get("SecurityOpt") if isinstance(host.get("SecurityOpt"), list) else []
        network = str(host.get("NetworkMode", ""))
        network_valid = network == "none" if role == "shadow" else (
            network not in {"host", "none"} and not network.startswith("container:"))
        if (host.get("ReadonlyRootfs") is not True or host.get("Privileged") is not False or
                host.get("CapDrop") != ["ALL"] or host.get("CapAdd") or
                not any(value in {"no-new-privileges", "no-new-privileges:true"}
                        for value in security) or not network_valid or host.get("PidMode") == "host" or
                type(host.get("PidsLimit")) is not int or not 0 < host["PidsLimit"] <= 512):
            raise ValueError("ROOTLESS_ROLE_ISOLATION_CHANGED")
        if isolated:
            if (host.get("Init") is not True or host.get("CpuShares") != CPU_SHARES[role] or
                    any(host.get(key, 0) != 0 for key in ("Memory", "NanoCpus", "CpuQuota")) or host.get("CpusetCpus")):
                raise ValueError("ROOTLESS_ROLE_ISOLATION_CHANGED")
        elif any(type(host.get(key)) is not int or not 0 < host[key] <= limit
                 for key, limit in (("Memory", 2 * 1024 ** 3), ("NanoCpus", 2_000_000_000))):
            raise ValueError("ROOTLESS_ROLE_ISOLATION_CHANGED")
        root = Path("/opt/porota-trading")
        expected_mounts = {"/app/data": (str(root / "data"), True),
                           "/app/operator": (str(home / ".config/porota-rc6/operator"), False)}
        if iol_observer:
            expected_mounts[IOL_CREDENTIAL_MOUNT] = (str(state / "attempts" / attempt / "iol-rest.env"), False)
        elif role == "observer":
            expected_mounts["/run/secrets/ppi_production.json"] = (
                str(root / ".secrets/ppi_production.json"), False)
        mounts = item.get("Mounts")
        tmpfs_sizes = {"/tmp": 128 * 1024 ** 2, "/home/botuser/.cache": 64 * 1024 ** 2,
                       "/home/botuser/.config": 16 * 1024 ** 2}
        binds = [mount for mount in mounts if isinstance(mount, dict) and
                 mount.get("Type") == "bind"] if isinstance(mounts, list) else []
        if (not isinstance(mounts, list) or len(binds) != len(expected_mounts) or
                {mount.get("Destination") for mount in binds} != set(expected_mounts) or
                any((mount.get("Source"), mount.get("RW")) != expected_mounts[mount["Destination"]]
                    for mount in binds) or
                any(not isinstance(mount, dict) or not
                    (mount.get("Type") == "bind" or
                     (mount.get("Type") == "tmpfs" and mount.get("Destination") in tmpfs_sizes))
                    for mount in mounts)):
            raise ValueError("ROOTLESS_ROLE_MOUNTS_CHANGED")
        tmpfs = host.get("Tmpfs") or {}
        if not isinstance(tmpfs, dict) or set(tmpfs) != set(tmpfs_sizes):
            raise ValueError("ROOTLESS_ROLE_TMPFS_CHANGED")
        for destination, options in tmpfs.items():
            flags = set(str(options).split(","))
            sizes = [re.fullmatch(r"size=(\d+)([kKmMgG]?)(?:[bB])?", flag)
                     for flag in flags if flag.startswith("size=")]
            if ({"rw", "noexec", "nosuid"} - flags or {"exec", "suid"} & flags or
                    len(sizes) != 1 or sizes[0] is None or
                    int(sizes[0].group(1)) * {"": 1, "k": 1024, "m": 1024 ** 2,
                                               "g": 1024 ** 3}[sizes[0].group(2).lower()] !=
                    tmpfs_sizes[destination]):
                raise ValueError("ROOTLESS_ROLE_TMPFS_CHANGED")
        ports = host.get("PortBindings") or {}
        if ports != ({"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8000"}]}
                     if role == "dashboard" else {}):
            raise ValueError("ROOTLESS_ROLE_PORTS_CHANGED")
    preopen = _observe_rootless_t10(home, uid, sha)
    if read_current() != original:
        raise ValueError("ROOTLESS_CURRENT_CHANGED")
    return SimpleNamespace(identity=identity, roles=dict(roles), preopen=preopen,
        current={"source_sha": sha, "source_tree": tree, "image_id": image, "attempt": attempt})


def audit_host(*, runner=subprocess.run):
    stage = "ROOTLESS_CONTEXT"
    try:
        context = _rootless_context()
        stage = "CHILD_AUDIT"
        proc = runner(["/usr/bin/docker", "--host", f"unix://{context.identity.socket}",
                       "container", "exec", context.roles["dashboard"], "python", "-B", "-c", CHILD],
                      capture_output=True, text=True, timeout=150, check=False,
                      env=context.identity.environment(), cwd="/")
        data = json.loads(proc.stdout) if proc.returncode == 0 and len(proc.stdout) < 32768 else {}
        if data.get("schema") != SCHEMA or data.get("read_only") is not True:
            raise ValueError("INVALID_AUDIT_RECEIPT")
        incoming = data.get("routes")
        routes = []
        if not isinstance(incoming, list):
            raise ValueError("INVALID_ROUTES")
        for item in incoming:
            if not isinstance(item, dict) or item.get("path") not in POSTCLOSE_ROUTES:
                raise ValueError("INVALID_ROUTE")
            code = item.get("http")
            routes.append({"path": item["path"], "http": code if type(code) is int and 100 <= code <= 599 else None,
                           "nav": item.get("nav") is True, "content": item.get("content") is True,
                           "elapsed_ms": item.get("elapsed_ms") if type(item.get("elapsed_ms")) is int and 0 <= item["elapsed_ms"] <= 60000 else None,
                           "slow_2s": item.get("slow_2s") is True,
                           "projection_ms": item.get("projection_ms") if type(item.get("projection_ms")) is int and 0 <= item["projection_ms"] <= 60000 else None,
                           "read_queries": item.get("read_queries") if type(item.get("read_queries")) is int and 0 <= item["read_queries"] <= 1000 else None,
                           "unverified_mentions": item.get("unverified_mentions") if type(item.get("unverified_mentions")) is int and 0 <= item["unverified_mentions"] <= 1000 else None,
                           "attention": item.get("attention") is True if item["path"] == "/" else None,
                           "error": item.get("error") if item.get("error") in {"BODY_LIMIT", "HTTP_UNAVAILABLE"} else None,
                           "visible_status_counts": {key:value for key,value in
                               (item.get('visible_status_counts') if isinstance(item.get('visible_status_counts'),dict) else {}).items()
                               if key in {'NO_VERIFICADO','STALE','FRESH','BLOCKED','ERROR','RUNNING','DEGRADED',
                                          'WAITING_MARKET','WAITING_WINDOW','NO_READY','RUNTIME_READY','COMMITTED_COHERENT_SHADOW','NO_VERIFICADO_AWAITING_RECONCILIATION','SHADOW_OBSERVING','FAIL_CLOSED','NO_OPERATIVO','OPERATIVO','AVAILABLE','UNAVAILABLE','READY','HOLD','WAITING','SAMPLED','PARTIAL','CONFLICT','HISTORY_STALE','HISTORY_GAPS','HISTORY_FUTURE_SESSION','HISTORY_CALENDAR_UNVERIFIED'}
                               and type(value) is int and 0<=value<=1000}})
        scope = data.get("audit_scope")
        expected = POSTCLOSE_ROUTES if scope == "POSTCLOSE_ALL" else ROUTES if scope == "MARKET_CRITICAL" else ()
        if not expected or tuple(row["path"] for row in routes) not in (expected, ()):
            raise ValueError("INCOMPLETE_ROUTES")
        sources = []
        for item in data.get("sources", []):
            if not isinstance(item, dict):
                continue
            name, state = item.get("component"), item.get("state")
            if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_:/.-]{0,63}", name)
                    or not isinstance(state, str) or not re.fullmatch(r"[A-Za-z0-9_:-]{1,40}", state)):
                continue
            safe = {"component": name, "state": state}
            for key in ("checked_age_seconds", "last_success_age_seconds"):
                value = item.get(key)
                safe[key] = value if type(value) is int and 0 <= value <= 365 * 86400 else None
            sources.append(safe)
        sync_rows = []
        for item in data.get("source_sync", []):
            if not isinstance(item, dict):
                continue
            name, state = item.get("source"), item.get("state")
            if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_:/.-]{0,63}", name)
                    or not isinstance(state, str) or not re.fullmatch(r"[A-Za-z0-9_:-]{1,40}", state)):
                continue
            safe = {"source": name, "state": state}
            for key in ("last_attempt_age_seconds", "last_success_age_seconds"):
                value = item.get(key)
                safe[key] = value if type(value) is int and 0 <= value <= 365 * 86400 else None
            sync_rows.append(safe)
        preopen_stat = data.get("preopen_receipt_stat")
        if type(preopen_stat) is not str or preopen_stat not in PREOPEN_RECEIPT_STAT_CODES:
            preopen_stat = "NO_VERIFICADO"
        complete = (len(routes) == len(expected) and all(
            row["http"] == 200 and row["nav"] and row["content"] and row["error"] is None
            for row in routes) and data.get("source_status") == "BOUNDED" and sources)
        status = ("ROUTES_DEGRADED" if any(row["slow_2s"] for row in routes) else "ROUTES_VERIFIED") if complete else "NO_VERIFICADO"
        profile = []
        for item in data.get("profile", []):
            if not isinstance(item, dict) or item.get("stage") not in {"counts", "positions", "balances", "risk", "performance_today"}:
                continue
            ms, queries = item.get("elapsed_ms"), item.get("read_queries")
            profile.append({"stage": item["stage"], "elapsed_ms": ms if type(ms) is int and 0 <= ms <= 60000 else None,
                            "read_queries": queries if type(queries) is int and 0 <= queries <= 1000 else None,
                            "state": item.get("state") if item.get("state") in {"READ_OK", "READ_ERROR"} else "NO_VERIFICADO"})
        balance_queries = []
        for item in data.get("balance_queries", []):
            if not isinstance(item, dict) or item.get("stage") not in {"LATEST_EQUITY", "VALUATION_COUNT", "VALUATION_ROWS", "EQUITY_SCHEMA", "VALUATION_SCHEMA", "OTHER"}:
                continue
            ms = item.get("elapsed_ms")
            balance_queries.append({"stage": item["stage"], "elapsed_ms": ms if type(ms) is int and 0 <= ms <= 60000 else None,
                                    "state": item.get("state") if item.get("state") in {"READ_OK", "READ_ERROR"} else "NO_VERIFICADO"})
        exits = data.get("equity_exits") if isinstance(data.get("equity_exits"), dict) else {}
        exit_status = exits.get("status") if exits.get("status") in {
            "BOUNDED", "TRUNCATED", "EMPTY", "SQLITE_UNAVAILABLE"} else "NO_VERIFICADO"
        sampled = exits.get("sampled")
        counts = {}
        if isinstance(exits.get("reasons"), dict):
            for reason in ("EOD_PAPER", "MAX_HOLD_PAPER", "SCALPING_MAX_HOLD_PAPER",
                           "STOP_PAPER", "TAKE_PROFIT_PAPER", "OTHER_OR_MISSING"):
                value = exits["reasons"].get(reason)
                if type(value) is int and 0 <= value <= 1000:
                    counts[reason] = value
        equity_exits = {"status": exit_status,
                        "sampled": sampled if type(sampled) is int and 0 <= sampled <= 1000 else None,
                        "truncated": exits.get("truncated") is True, "reasons": counts}
        day = data.get("paper_today") if isinstance(data.get("paper_today"), dict) else {}
        def bounded(value, limit=1000):
            return value if type(value) is int and 0 <= value <= limit else None
        def count_map(source, allow):
            return {key: bounded(value) for key, value in source.items()
                    if key in allow and bounded(value) is not None} if isinstance(source, dict) else {}
        paper_today = {"status": day.get("status") if day.get("status") in
                       {"BOUNDED", "TRUNCATED", "SQLITE_UNAVAILABLE"} else "NO_VERIFICADO",
                       "art_date": day.get("art_date") if isinstance(day.get("art_date"), str) and
                       re.fullmatch(r"20[0-9]{2}-[01][0-9]-[0-3][0-9]", day["art_date"]) else None,
                       "sampled": bounded(day.get("sampled")), "truncated": day.get("truncated") is True,
                       "opened_today": bounded(day.get("opened_today")),
                       "closed_today": bounded(day.get("closed_today")),
                       "wins_today": bounded(day.get("wins_today")),
                       "invalid_net_pnl": bounded(day.get("invalid_net_pnl")),
                       "families_closed": count_map(day.get("families_closed"),
                           {"ACCIONES","BONOS","LETRAS","CEDEARS","ON","FCI","OPCIONES","FUTUROS","CAUCIONES","OTHER_OR_MISSING"}),
                       "equity_close_reasons_today": count_map(day.get("equity_close_reasons_today"),
                           {"EOD_PAPER","STOP_PAPER","TAKE_PROFIT_PAPER","MAX_HOLD_PAPER",
                            "SCALPING_MAX_HOLD_PAPER","OTHER_OR_MISSING"})}
        attempt = data.get("caucion_attempt") if isinstance(data.get("caucion_attempt"), dict) else {}
        worker_hold_today = (attempt.get("worker_status") in {"BOUNDED", "TRUNCATED"}
                             and attempt.get("worker_latest_today") is True
                             and attempt.get("worker_latest_result") == "HOLD")
        worker_code = attempt.get("worker_latest_code") if worker_hold_today else None
        caucion_attempt = {"status": attempt.get("status") if attempt.get("status") in
                           {"BOUNDED", "TRUNCATED", "EMPTY", "SQLITE_UNAVAILABLE"} else "NO_VERIFICADO",
                           "sampled": bounded(attempt.get("sampled"),10),
                           "latest_age_seconds": bounded(attempt.get("latest_age_seconds"),365*86400),
                           "latest_today": attempt.get("latest_today") is True,
                           "latest_result": attempt.get("latest_result") if attempt.get("latest_result") in
                           {"PLACED_SIMULATED", "HOLD", "SKIPPED", "BLOCKED", "OTHER_OR_MISSING"} else "NO_VERIFICADO",
                           "has_paper_id": attempt.get("has_paper_id") is True,
                           "today_attempts": bounded(attempt.get("today_attempts"),10),
                           "worker_status": attempt.get("worker_status") if attempt.get("worker_status") in
                           {"BOUNDED","TRUNCATED","EMPTY","SQLITE_UNAVAILABLE"} else "NO_VERIFICADO",
                           "worker_attempts_today": bounded(attempt.get("worker_attempts_today"),10),
                           "worker_latest_today": attempt.get("worker_latest_today") is True,
                           "worker_latest_age_seconds": bounded(attempt.get("worker_latest_age_seconds"),365*86400),
                           "worker_latest_result": attempt.get("worker_latest_result") if attempt.get("worker_latest_result") in
                           {"PLACED_SIMULATED","HOLD","SKIPPED","BLOCKED","OTHER_OR_MISSING"} else "NO_VERIFICADO",
                           "worker_latest_code": ((worker_code if worker_code in CAUCION_HOLD_SAFE_CODES
                                                  else "OTHER_OR_UNVERIFIED") if isinstance(worker_code, str)
                                                  else "OTHER_OR_UNVERIFIED") if worker_hold_today else "NO_VERIFICADO"}
        clocks=data.get('identity_clocks') if isinstance(data.get('identity_clocks'),dict) else {}
        clock_rows=[]
        for row in clocks.get('rows',[])[:10] if isinstance(clocks.get('rows'),list) else []:
            if not isinstance(row,dict): continue
            names=('symbol','family','market','currency','settlement')
            if not all(isinstance(row.get(k),str) and re.fullmatch(r'[A-Za-z0-9_:/.-]{1,40}',row[k]) for k in names): continue
            safe={k:row[k] for k in names}
            for k in ('book_freshness','trade_freshness','receipt_freshness'):
                safe[k]=row.get(k) if row.get(k) in {'FRESH','STALE','NO_VERIFICADO'} else 'NO_VERIFICADO'
            for k in ('book_at','trade_at','received_at'):
                value=row.get(k)
                safe[k]=value if isinstance(value,str) and re.fullmatch(r'[0-9TtZz:+. -]{10,40}',value) else None
            clock_rows.append(safe)
        identity_clocks={'status':clocks.get('status') if clocks.get('status') in {'BOUNDED','NO_VERIFICADO','UNAVAILABLE'} else 'NO_VERIFICADO',
                         'scope':'MAX_10_IDENTITIES_LAST_500_RECORDS_OPEN_PRIORITY_NOT_GLOBAL', 'rows':clock_rows}
        return {"schema": SCHEMA, "read_only": True, "audit_scope": scope, "status": status,
                "routes": routes, "sources": sources[:80], "source_sync": sync_rows[:10],
                "source_sync_status": data.get("source_sync_status") if data.get("source_sync_status") in
                {"BOUNDED", "EMPTY", "TRUNCATED", "SQLITE_UNAVAILABLE"} else "NO_VERIFICADO",
                "history_cutoff_repair": data.get("history_cutoff_repair") if data.get("history_cutoff_repair") in
                {"COMPLETE", "INCOMPLETE", "MISSING_TABLE", "MISSING_ROW", "SQLITE_UNAVAILABLE"} else "NO_VERIFICADO",
                "profile": profile[:5], "balance_queries": balance_queries[:10], "equity_exits": equity_exits,
                "paper_today": paper_today, "caucion_attempt": caucion_attempt,
                "preopen_receipt_stat": preopen_stat,
                "preopen_t10": getattr(context, "preopen", {"status": "NO_VERIFICADO"}),
                "identity_clocks":identity_clocks,
                "profile_status": data.get("profile_status") if data.get("profile_status") in {"BOUNDED", "UNAVAILABLE"} else "NO_VERIFICADO",
                "source_status": data.get("source_status") if data.get("source_status") in
                {"BOUNDED", "TRUNCATED", "EMPTY", "SQLITE_UNAVAILABLE", "NO_VERIFICADO"} else "NO_VERIFICADO"}
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.TimeoutExpired) as exc:
        code = str(exc) if stage == "ROOTLESS_CONTEXT" and type(exc) is ValueError else ""
        return {"schema": SCHEMA, "read_only": True, "status": "NO_VERIFICADO",
                "rootless_probe_reason": (code if code in ROOTLESS_SAFE_REASONS
                                          else "ROOTLESS_UNCLASSIFIED"),
                "routes": [], "sources": [], "source_status": "NO_VERIFICADO",
                "source_sync": [], "source_sync_status": "NO_VERIFICADO",
                "history_cutoff_repair": "NO_VERIFICADO",
                "preopen_receipt_stat": "NO_VERIFICADO"}


if __name__ == "__main__":
    if sys.argv[1:] != ["dashboard-host"]:
        raise SystemExit("INVALID_ACTION")
    print(json.dumps(audit_host(),sort_keys=True,separators=(",",":")))
