"""Offhost synthetic mixed-family full JSON equivalence and CPU comparison."""
from pathlib import Path
import gc, importlib.util, json, statistics, tempfile, time, sqlite3, sys
from rc6_dynamic_universe.common import digest
BASE=Path(__file__).resolve().parent
sys.path.insert(0,str(BASE/'suite/tests'))
from test_rc6_shadow_family_runtime import fixture_db,instrument,AT

def load(label):
    spec=importlib.util.spec_from_file_location('rc6_shadow_runtime._bench_'+label, BASE/label/'families.py')
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

def build(path,n=6000):
    families=('ACCIONES','CEDEARS','ETFS','BONOS','LETRAS','OBLIGACIONES','OPCIONES','FUTUROS','CAUCIONES','FCI')
    catalog=[instrument(f'T{i:05d}',families[i%len(families)]) for i in range(n)]
    db=fixture_db(path,catalog)
    with sqlite3.connect(db) as c:
        # Exact source row structures; some stale quotes and missing fields.
        for i,row in enumerate(catalog):
            if i%3:continue
            c.execute("""INSERT INTO market_snapshots(source,symbol,asset_class,market,currency,settlement,last,bid,ask,bid_size,ask_size,observed_at,trade_at,book_at,contract_json)
               VALUES('PPI_MARKETDATA',?,?,?,?,?,'100','99.95','100.05','100','100',?,?,?,?)""",
               (*[row[k] for k in ('ticker','instrument_type','market','currency','settlement')],AT.isoformat(),AT.isoformat(),AT.isoformat(),
                json.dumps({'family':row['instrument_type'],'cash_multiplier':1,'metadata_source':'FIXTURE'})))
        for i,row in enumerate(catalog):
            if i%5==1:
                c.execute("UPDATE financial_instrument_catalog SET metadata_json=? WHERE ticker=?",
                          (json.dumps({'fixed_income_analytics':{'duration':2,'yield':.1},'cedear_features':{'ratio':5}}),row['ticker']))
    return db,catalog

def main():
    mods={label:load(label) for label in ('before','after')}
    with tempfile.TemporaryDirectory() as d:
        db,catalog=build(Path(d))
        samples={k:[] for k in mods}
        hashes={}
        for mode in ('before','after','after','before','before','after'):
            gc.collect()
            at=time.process_time()
            value=mods[mode].family_reports(db,as_of=AT,catalog=catalog,compact_missing=True)
            cpu=time.process_time()-at
            hashes[mode]=digest(value)
            assert value['catalog_count']==len(catalog) and value['catalog_preserved']
            assert not value['evidence_read']['errors']
            samples[mode].append(cpu)
            del value
        assert hashes['before']==hashes['after'],hashes
        print('catalog',len(catalog),'identical full digest',hashes['before'])
        for name,rows in samples.items():
            print(name,'median CPU seconds',round(statistics.median(rows),4),'samples',rows)
if __name__=='__main__':main()
