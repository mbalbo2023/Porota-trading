"""Deterministic synthetic inputs; no live sources, order or trading APIs."""
import json
from dataclasses import replace
from decimal import Decimal as D
from allocation import Candidate, Budget, Limit, first_come, optimized, usage


def fixture():
    def c(symbol, family, currency, sequence, max_lots, cash, fees, risk, exposure, score, margin='0'):
        return Candidate((symbol, family, 'BYMA', currency, '24HS'), sequence, 1, 1, max_lots,
                         *map(D, (cash, fees, margin, risk, exposure, score)))
    candidates = [
        c('SYN-A', 'CEDEARS', 'ARS', 1, 2, '2500', '20', '15', '2500', '40'),
        c('SYN-B', 'CEDEARS', 'ARS', 2, 1, '2000', '20', '12', '2000', '35'),
        c('SYN-C', 'ACCIONES', 'ARS', 3, 2, '2800', '20', '20', '2800', '110'),
        c('SYN-D', 'BONOS_CER', 'ARS', 4, 2, '2500', '15', '12', '2500', '90'),
        c('SYN-E', 'BONOS', 'USD', 5, 2, '30', '1', '5', '30', '60', margin='10'),
    ]
    L = lambda cap, used: Limit(D(cap), D(used))
    budget = Budget(cash={'ARS': L('12000', '1000'), 'USD': L('100', '20')},
                    exposure={('CEDEARS','ARS'): L('8500','1000'), ('ACCIONES','ARS'): L('6000','0'),
                              ('BONOS_CER','ARS'): L('6000','0'), ('BONOS','USD'): L('70','0')},
                    risk=L('100','10'), slot_capacity=3, committed_slots=1)
    return candidates, budget


def main():
    import sys
    import scipy, numpy
    cs, base = fixture()
    print(json.dumps({'experiment': 'SYNTHETIC_OFFLINE_ONLY', 'python': sys.version.split()[0],
                      'scipy': scipy.__version__, 'numpy': numpy.__version__}))
    for slots in (1,2,3):
        budget = replace(base, slot_capacity=base.committed_slots+slots)
        for name,res in [('first_come', first_come(cs,budget)), ('milp', optimized(cs,budget,time_limit_seconds=2.0))]:
            print(json.dumps({'new_slot_limit':slots, 'method':name, 'status':res.status,
                              'lots': [{'identity': list(k), 'lots': x} for k,x in res.allocation.items()],
                              'synthetic_score':str(res.score),
                              'new_usage':usage(cs,budget,res) if res.score is not None else None}, default=str))

if __name__ == '__main__':
    main()
