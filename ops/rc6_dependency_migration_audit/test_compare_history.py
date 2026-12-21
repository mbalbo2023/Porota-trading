import unittest
from decimal import Decimal as D
from compare_history import (
 exact_scale, decimal_group, pandas_group, compare_group,
)
def row(net,fees,day="2026-12-16",family="BONOS",currency="ARS"):
 return {"day":day,"family":family,"currency":currency,"net":D(net),"fees":D(fees),"gross":D(net)+D(fees)}
class MigrationAudit(unittest.TestCase):
 def test_exact_decimal_and_fixed_point_preserve_group_currency_and_sign(self):
  rows=[row("1.234567","0.12"),row("-2.345678","0.13"),
        row("0","0","2026-12-17"),row("9.001","0.007",currency="USD")]
  expected=decimal_group(rows)
  q,_=exact_scale(rows)
  self.assertEqual(q,D("0.000001"))
  for mode in ("int64","decimal_object"):
   actual=pandas_group(rows,mode=mode)
   self.assertEqual(expected,actual)
   self.assertEqual(compare_group(expected,actual,q)["exact_all_fields"],len(expected))
 def test_overflow_fail_closed(self):
  with self.assertRaisesRegex(ValueError,"FIXED_POINT_OVERFLOW_RISK"):
   exact_scale([row("9223372036854775807","0"),row("1","0")])
 def test_float_nonexact_is_not_monetary_authority(self):
  rows=[row("0.1","0.2"),row("0.2","0.3")]
  q,_=exact_scale(rows)
  comp=compare_group(decimal_group(rows),pandas_group(rows,mode="float64"),q)
  self.assertEqual(comp["exact_all_fields"],0)
  self.assertEqual(comp["at_recorded_quantum_all_fields"],1)
if __name__=="__main__": unittest.main()
