import hashlib
import math
from pathlib import Path
import tempfile
import unittest
import zipfile

from lab_finance import price_reference, synthetic_returns
from wheel_lock import wheel_entries

def tiny_wheel(path, name, version):
    with zipfile.ZipFile(path,"w") as z:
        z.writestr(f"{name}-{version}.dist-info/METADATA",f"Name: {name}\nVersion: {version}\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()

class Fixtures(unittest.TestCase):
    def test_put_call_parity(self):
        S,K,T,r,sigma=100,103,.5,.05,.2
        self.assertTrue(math.isclose(price_reference(S,K,T,r,sigma)-price_reference(S,K,T,r,sigma,False),S-K*math.exp(-r*T),abs_tol=1e-12))
    def test_generator_prefix_does_not_depend_on_holdout(self):
        import numpy as np
        self.assertTrue(np.array_equal(synthetic_returns(40),synthetic_returns(100)[:40]))
    def test_wheel_pinned_and_reject_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); wheels=root/"wheels"; wheels.mkdir()
            f=wheels/"fixture-1.0-py3-none-any.whl"
            approved={"fixture":("1.0",{"311":tiny_wheel(f,"fixture","1.0")})}
            declared=root/"requirements.txt"; declared.write_text("fixture==1.0\n")
            entries=wheel_entries(wheels,declared,"311",approved)
            self.assertEqual(entries[0]["name"],"fixture")
            tiny_wheel(f,"fixture","2.0")
            with self.assertRaises(ValueError): wheel_entries(wheels,declared,"311",approved)
    def test_wheel_source_and_unpinned_dependency_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); wheels=root/"wheels"; wheels.mkdir()
            declared=root/"requirements.txt";declared.write_text("fixture>=1.0\n")
            with self.assertRaises(ValueError): wheel_entries(wheels,declared,"311",{})
            declared.write_text("fixture==1.0\n")
            (wheels/"fixture.tar.gz").write_bytes(b"not-a-wheel")
            with self.assertRaises(ValueError): wheel_entries(wheels,declared,"311",{})
    def test_direct_wheel_missing_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); wheels=root/"wheels"; wheels.mkdir()
            declared=root/"requirements.txt";declared.write_text("fixture==1.0\n")
            with self.assertRaises(ValueError): wheel_entries(wheels,declared,"311",{})
if __name__=="__main__": unittest.main()
