"""Compare full and planning reads on the same synthetic ledger, offline only.

Use PYTHONPATH=... pointing to the candidate checkout and its test dependencies.
No runtime access. Memory column is Python allocations during the read, not RSS.
"""
import gc
import hashlib
import json
from pathlib import Path
import runpy
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns, process_time_ns
import tracemalloc

import pytest
import bu_instrument_catalog as cat
from rc6_iol_market_gateway import iol_gateway_identities


def bench(base):
    fixture=runpy.run_path(str(Path(cat.__file__).resolve().parent/"tests/test_rc6_303_catalog_identity.py"))
    with pytest.MonkeyPatch.context() as mp:
        path=fixture["database"].__wrapped__(Path(base),mp)
        with fixture["closing"](fixture["sqlite3"].connect(path)) as conn,conn:
            fixture["_mixed_catalog"](conn)
        def entry(flag):
            return cat.iol_spot_catalog(fixture["_Reader"](path),now=fixture["NOW"],
                                        include_contracts=True,scanner_plan=flag)
        def profile(flag,measure=False):
            gc.collect()
            if measure:
                tracemalloc.start()
            begin, cpu=perf_counter_ns(),process_time_ns()
            view=entry(flag)
            supported=iol_gateway_identities(view)
            request={(k[0],k[1],k[4]):k for k in view if k in supported}
            elapsed=(perf_counter_ns()-begin)/1e6
            consumed=(process_time_ns()-cpu)/1e6
            peak=None
            if measure:
                peak=tracemalloc.get_traced_memory()[1]
                tracemalloc.stop()
            sha=hashlib.sha256()
            for k in view:
                data=json.dumps([k,view[k]],sort_keys=True,ensure_ascii=False,allow_nan=False)
                sha.update(data.encode()+b"\n")
            return [len(view),len(request),sha.hexdigest()],elapsed,consumed,peak
        baseline=profile(False)
        cold=profile(True)
        assert baseline[0]==cold[0]
        results={False:[],True:[]}
        for n in range(8):
            for flag in [bool(n%2),not bool(n%2)]:
                row=profile(flag)
                assert baseline[0]==row[0]
                results[flag].append(row)
        print("bindings",baseline[0],"cold",baseline[1:3],cold[1:3])
        for flag in (False,True):
            row=profile(flag,True)
            assert baseline[0]==row[0]
            print("plan",flag,"wall_ms",round(median(x[1] for x in results[flag]),3),
                  "cpu_ms",round(median(x[2] for x in results[flag]),3),"peak_bytes",row[3])


if __name__=="__main__":
    assert __debug__
    with TemporaryDirectory() as root:
        bench(root)
