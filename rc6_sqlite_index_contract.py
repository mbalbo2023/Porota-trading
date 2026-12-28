"""Single native SQLite index owner. No host command or authority issuer.

Startup initializes only fresh/empty tables. Populated existing schema
transitions require the independently authorized drained deploy owner.
"""
from __future__ import annotations
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3

# Exact former names and definitions are retirement identifiers, never aliases.
# (old, new, table, expression, key shape, predicate, parameters)
RETIRED_INDEX_SPECS = (
    ("idx_shadow_snapshot_observed_jd", "idx_rc6_market_snapshot_observed_jd",
     "market_snapshots", "julianday(observed_at),id", ((None,0),("id",0)),
     "julianday(observed_at)=julianday(?)", ("2026-12-24T12:00:00+00:00",)),
    ("idx_shadow_event_type_at_jd", "idx_rc6_paper_event_type_at_jd",
     "paper_events", "event_type,julianday(event_at)", (("event_type",0),(None,0)),
     "event_type=? AND julianday(event_at)>=julianday(?)", ("SCANNER_FAILURE","2026-12-24T12:00:00+00:00")),
    ("idx_shadow_catalog_order", "idx_rc6_catalog_contract_order",
     "financial_instrument_catalog", "instrument_type,market,currency,ticker,settlement,status,capability",
     (("instrument_type",0),("market",0),("currency",0),("ticker",0),("settlement",0),("status",0),("capability",0)),
     "instrument_type=? AND market=? AND currency=? AND ticker=? AND settlement=?",
     ("ACCIONES","BYMA","ARS","GGAL","A-24HS")),
    ("idx_shadow_intraday_event_jd", "idx_rc6_intraday_event_jd",
     "ppi_intraday_points", "julianday(event_at) DESC", ((None,1),),
     "julianday(event_at)>=julianday(?)", ("2026-12-24T12:00:00+00:00",)),
    ("idx_shadow_candidate_evaluated_jd", "idx_rc6_scalping_candidate_evaluated_jd",
     "scalping_candidates", "julianday(evaluated_at),id", ((None,0),("id",0)),
     "julianday(evaluated_at)>=julianday(?)", ("2026-12-24T12:00:00+00:00",)),
)
OWNER_TABLES = {
    "PAPER": frozenset({"market_snapshots","paper_events"}),
    "CATALOG": frozenset({"financial_instrument_catalog"}),
    "INTRADAY": frozenset({"ppi_intraday_points","scalping_candidates"}),
}


def _retired_index_specs(owner):
    if owner == "ALL":
        return RETIRED_INDEX_SPECS
    if owner not in OWNER_TABLES:
        raise ValueError("RC6_INDEX_OWNER_INVALID")
    return tuple(spec for spec in RETIRED_INDEX_SPECS if spec[2] in OWNER_TABLES[owner])


def _sha(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def _sql_key(value):
    # Finite DDL contains no quoted identifiers/literals. Different expressions,
    # column order, collations or predicates cannot match.
    return re.sub(r"\s+","",value.rstrip(";")).casefold() if isinstance(value,str) else None


def _ddl(name,spec):
    return f"CREATE INDEX {name} ON {spec[2]}({spec[3]})"


def _entry(connection,name):
    row=connection.execute("SELECT name,type,tbl_name,sql FROM sqlite_schema WHERE name=? COLLATE NOCASE",(name,)).fetchone()
    if row is None:
        return None
    if row[0]!=name:
        raise ValueError("RC6_INDEX_NONCANONICAL_IDENTITY:"+name)
    return tuple(row[1:])


def _index_definition(connection,name,spec):
    entry=_entry(connection,name)
    if entry is None:
        return None
    if entry[:2]!=("index",spec[2]) or _sql_key(entry[2])!=_sql_key(_ddl(name,spec)):
        raise ValueError("RC6_INDEX_DEFINITION_MISMATCH:"+name)
    rows=connection.execute(f"PRAGMA index_xinfo({name})").fetchall()
    keys=tuple((r[2],r[3]) for r in rows if r[5]==1)
    if keys!=spec[4] or any(str(r[4]).upper()!="BINARY" or (r[2] is None and r[1]!=-2)
                             for r in rows if r[5]==1):
        raise ValueError("RC6_INDEX_KEY_SHAPE_MISMATCH:"+name)
    return entry[2]


def _search_plan(connection,spec):
    name=spec[1]
    query=f"EXPLAIN QUERY PLAN SELECT 1 FROM {spec[2]} INDEXED BY {name} WHERE {spec[5]}"
    plan=tuple(str(row[3]) for row in connection.execute(query,spec[6]))
    if not any("SEARCH" in row and name in row for row in plan):
        raise ValueError("RC6_INDEX_QUERY_PLAN_UNVERIFIED:"+name)
    return plan


def _index_bytes(connection,name):
    # Optional evidence: size not inferred when SQLite dbstat is unavailable.
    try:
        value=connection.execute("SELECT sum(pgsize) FROM dbstat WHERE name=?",(name,)).fetchone()[0]
        return value if type(value) is int and value>0 else None
    except sqlite3.DatabaseError:
        return None


def inspect_index_transition(connection,owner="ALL",*,measure=False):
    """Read-only exact-schema plan; absence is not a physical receipt."""
    rows=[]
    for spec in _retired_index_specs(owner):
        legacy,native,table=spec[:3]
        old_sql=_index_definition(connection,legacy,spec)
        new_sql=_index_definition(connection,native,spec)
        table_entry=_entry(connection,table)
        if table_entry is None:
            if old_sql is not None or new_sql is not None:
                raise ValueError("RC6_INDEX_TABLE_MISMATCH:"+table)
            state="TABLE_ABSENT"
        else:
            if table_entry[0]!="table":
                raise ValueError("RC6_INDEX_TABLE_MISMATCH:"+table)
            if old_sql and new_sql:
                state="BOTH_EXACT"
            elif old_sql:
                state="LEGACY_EXACT"
            elif new_sql:
                state="NATIVE_EXACT"
            else:
                state=("MISSING_POPULATED" if connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                       else "MISSING_EMPTY")
        rows.append({"legacy":legacy,"native":native,"table":table,"state":state,
                     "table_sql":table_entry[2] if table_entry else None,
                     "legacy_sql":old_sql,"native_sql":new_sql,
                     "legacy_bytes":_index_bytes(connection,legacy) if old_sql and measure else None,
                     "native_plan":list(_search_plan(connection,spec)) if new_sql else None})
    database=next((row[2] for row in connection.execute("PRAGMA database_list") if row[1]=="main"),None)
    if database:
        path=Path(database)
        if path.is_symlink() or not path.is_file():
            raise ValueError("RC6_INDEX_DATABASE_IDENTITY_UNVERIFIED")
        info=path.stat()
        identity={"path":str(path),"device":info.st_dev,"inode":info.st_ino}
    else:
        identity={"path":None,"device":None,"inode":None}
    report={"schema":"rc6.sqlite-index-transition.v1","owner":owner,"database_file":identity,
            "database_schema_version":connection.execute("PRAGMA schema_version").fetchone()[0],
            "page_count":connection.execute("PRAGMA page_count").fetchone()[0],
            "page_size":connection.execute("PRAGMA page_size").fetchone()[0],
            "freelist_count":connection.execute("PRAGMA freelist_count").fetchone()[0],
            "indexes":rows}
    return {**report,"plan_sha256":_sha(report)}


def require_schema_owner_ready(connection,owner="ALL"):
    """Before schema writer: old/populated missing indexes require deploy owner."""
    for row in inspect_index_transition(connection,owner)["indexes"]:
        if row["state"] not in {"TABLE_ABSENT","MISSING_EMPTY","NATIVE_EXACT"}:
            raise ValueError("RC6_INDEX_DEPLOY_TRANSITION_REQUIRED:"+row["native"]+":"+row["state"])


def require_existing_database_ready(path):
    """Open existing source read-only before initialization changes WAL."""
    source=Path(path).absolute()
    if any(part.is_symlink() for part in (source,*source.parents)) or not source.is_file():
        raise ValueError("RC6_INDEX_DATABASE_IDENTITY_UNVERIFIED")
    uri=source.as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True,timeout=5)) as connection:
        require_schema_owner_ready(connection)


def initialize_fresh_indexes(connection,owner):
    """Common schema owner; never rebuilds a populated noncanonical table."""
    require_schema_owner_ready(connection,owner)
    for spec,row in zip(_retired_index_specs(owner),inspect_index_transition(connection,owner)["indexes"]):
        if row["state"]=="MISSING_EMPTY":
            connection.execute(_ddl(spec[1],spec))
            _index_definition(connection,spec[1],spec)
            _search_plan(connection,spec)
        elif row["state"]!="NATIVE_EXACT":
            raise ValueError("RC6_INDEX_NATIVE_TABLE_REQUIRED:"+row["table"])


def execute_exact_index_transition(connection, *, expected_plan_sha256, verify_external_authorization):
    """Atomic lower-level transition; never startup or an authority issuer.

    Caller must be exclusive deploy owner with independently verified reader/
    writer drain, exact DB identity, measured actual free reserve (including
    overlapping indexes and WAL), and exact plan review. No trusted host
    integration or CLI supplied by this module.
    """
    if connection.in_transaction:
        raise ValueError("RC6_INDEX_TRANSITION_TRANSACTION_OUTSTANDING")
    plan=inspect_index_transition(connection,measure=True)
    if plan["database_file"]["path"] is None:
        raise ValueError("RC6_INDEX_TRANSITION_DATABASE_FILE_REQUIRED")
    if plan["plan_sha256"]!=expected_plan_sha256:
        raise ValueError("RC6_INDEX_TRANSITION_PLAN_CHANGED")
    if verify_external_authorization is None or verify_external_authorization(plan) is not True:
        raise ValueError("RC6_INDEX_TRANSITION_EXTERNAL_AUTHORITY_REQUIRED")
    connection.execute("BEGIN IMMEDIATE")
    try:
        if inspect_index_transition(connection,measure=True)["plan_sha256"]!=expected_plan_sha256:
            raise ValueError("RC6_INDEX_TRANSITION_PLAN_CHANGED")
        for spec,row in zip(_retired_index_specs("ALL"),plan["indexes"]):
            old,new=spec[:2]
            if row["state"]=="TABLE_ABSENT":
                continue
            if row["state"] in {"LEGACY_EXACT","MISSING_EMPTY","MISSING_POPULATED"}:
                connection.execute(_ddl(new,spec))
            _index_definition(connection,new,spec)
            _search_plan(connection,spec)
            if row["state"] in {"LEGACY_EXACT","BOTH_EXACT"}:
                # Drop exact obsolete index only, never table or row.
                _index_definition(connection,old,spec)
                connection.execute(f"DROP INDEX {old}")
        require_schema_owner_ready(connection)
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    return inspect_index_transition(connection)
