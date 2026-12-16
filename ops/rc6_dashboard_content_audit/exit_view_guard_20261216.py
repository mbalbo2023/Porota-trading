"""Guard the audit query that reads an exit book. Product evidence remains separate."""
import ast
from pathlib import Path
import sqlite3


def check():
    source=Path(__file__).with_name('read_wheel_now.py').read_text()
    embedded,=[ast.literal_eval(n.value) for n in ast.parse(source).body
               if isinstance(n,ast.Assign) and getattr(n.targets[0],'id','')=='OBSERVER']
    fn,=[node for node in ast.walk(ast.parse(embedded)) if isinstance(node,ast.FunctionDef) and node.name=='exit_latency']
    space={}
    for name in ("nat","check_wire"):
        only,=[n for n in ast.walk(fn) if isinstance(n,ast.FunctionDef) and n.name==name]
        exec(compile(ast.Module(body=[only],type_ignores=[]),'wire','exec'),space)
    wire=space["check_wire"]
    def run(family,metadata,reuse,calls,age):
        wire(family,metadata,dict(asset_reused=reuse,wire_calls=calls),age)
    run("ACCIONES",True,True,0,10000000)
    run("BONOS",False,False,1,0)
    for case in [("ACCIONES",False,True,0,1),("ACCIONES",True,True,False,1),
                 ("BONOS",True,True,0,1),("ETFS",True,True,1,1),("ETFS",True,True,0,120000001),
                 ("CEDEARS",True,False,0,1),("CEDEARS",False,False,0,0)]:
        try:run(*case)
        except AssertionError:continue
        raise AssertionError(case)
    sql,=[x.value for x in ast.walk(fn) if isinstance(x,ast.Constant) and isinstance(x.value,str)
          and 'SELECT * FROM market_snapshots WHERE id=?' in x.value]
    db=sqlite3.connect(':memory:')
    db.execute("CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,source,contract_json,iol_native_rest_book)")
    db.executemany("INSERT INTO market_snapshots VALUES (?,?,?,?)",[
        (1,'PRODUCTION_PAPER','{}',None),(2,'PRODUCTION_PAPER','{}','{}'),
        (3,'SHADOW','{}',None),(4,'PRODUCTION_PAPER','{}','x'*16385),
        (5,'PRODUCTION_PAPER','x'*65537,None),(6,'PRODUCTION_PAPER',None,None)])
    db.commit()
    db.execute('PRAGMA query_only=ON')
    assert [i for i in range(1,7) if db.execute(sql,(i,)).fetchone()]==[1,2]
    assert 'iol_quote_book_fields(q,term.key,consumer="exit_reader")' in embedded
    assert 'native is None and q.metadata_source=="IOL_REST"' in embedded
    # Read the most recent 100 records plus context, with one overflow row.
    sql,=[x.value for x in ast.walk(fn) if isinstance(x,ast.Constant) and isinstance(x.value,str)
          and "SELECT id,event_at FROM paper_events INDEXED BY" in x.value]
    with sqlite3.connect(":memory:") as con:
        con.executescript("""CREATE TABLE paper_events(id INTEGER PRIMARY KEY,event_at TEXT,event_type TEXT,source TEXT);
             CREATE INDEX idx_shadow_event_type_at_jd ON paper_events(event_type,julianday(event_at));""")
        con.executemany("INSERT INTO paper_events VALUES(?,?,?,?)",
            [(i,"2026-12-16T13:00:00Z" if i==1 else "2026-12-16T14:00:01Z" if i%3 else "2026-12-16T14:00:00Z",
             "IOL_EXIT_BOOK_PERSISTED" if i%5 else "UNRELATED","PRODUCTION_PAPER" if i%7 else "SHADOW") for i in range(1,6300)])
        con.execute("INSERT INTO paper_events VALUES(6300,'2026-12-16T15:00:00Z','IOL_EXIT_BOOK_PERSISTED','PRODUCTION_PAPER')")
        con.commit()
        con.execute("PRAGMA query_only=ON")
        bounds=("2026-12-16T13:30:00Z","2026-12-16T14:00:01Z")
        plan=con.execute("EXPLAIN QUERY PLAN "+sql,bounds).fetchall()
        assert any("SEARCH" in p[3] and "idx_shadow_event_type_at_jd" in p[3] for p in plan)
        assert not any("TEMP B-TREE" in p[3] for p in plan)
        changes=con.total_changes
        budget=[]
        def tick():
            budget.append(1)
            return 0
        con.set_progress_handler(tick,100)
        new=con.execute(sql,bounds).fetchall()
        reads=len(budget)
        budget.clear()
        old=con.execute(sql.replace("LIMIT 161","LIMIT 4097"),bounds).fetchall()
        assert len(new)==161 and len(old)==4097 and new==old[:161]
        assert reads*10<len(budget) and con.total_changes==changes
        print("EXIT_TAIL_EQUIVALENT",len(new),"units",reads,len(budget))
    assert "recent=list(times)[:100]" in embedded and "tail_limit=160,bounded=len(rows)>160" in embedded
    print('PASS equity without FI payload, debt with receipt, size limits and source restriction')


if __name__=='__main__':
    assert __debug__
    check()
