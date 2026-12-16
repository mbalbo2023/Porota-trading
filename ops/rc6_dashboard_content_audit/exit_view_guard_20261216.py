"""Guard the audit query that reads an exit book. Product evidence remains separate."""
import ast
from pathlib import Path
import sqlite3


def check():
    source=Path(__file__).with_name('read_wheel_now.py').read_text()
    embedded,=[ast.literal_eval(n.value) for n in ast.parse(source).body
               if isinstance(n,ast.Assign) and getattr(n.targets[0],'id','')=='OBSERVER']
    fn,=[node for node in ast.walk(ast.parse(embedded)) if isinstance(node,ast.FunctionDef) and node.name=='exit_latency']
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
    print('PASS equity without FI payload, debt with receipt, size limits and source restriction')


if __name__=='__main__':
    assert __debug__
    check()
