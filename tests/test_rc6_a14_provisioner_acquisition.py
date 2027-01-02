"""Offline negative security tests; no API, no token and no official seal."""
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from scripts import rc6_a14_provisioner_acquisition as acquisition

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = ROOT / "scripts/rc6_a14_provisioner_acquisition.py"


def _isolated(body, *args):
    bootstrap = ('import importlib.util,sys;'
                 'p=sys.argv.pop(1);'
                 's=importlib.util.spec_from_file_location("test_wrapper",p);'
                 'm=importlib.util.module_from_spec(s);s.loader.exec_module(m);')
    return subprocess.run([sys.executable, "-I", "-S", "-B", "-c", bootstrap+body,
                           str(WRAPPER), *map(str,args)], text=True, capture_output=True, check=False)


def test_unsealed_exact_source_holds_before_context_token_transport_or_write():
    body = """
from pathlib import Path
class Env(dict):
 def pop(self,*args): raise AssertionError("token read")
def forbidden(*args): raise AssertionError("context or transport invoked")
original=m._load_verified
def negative_only(raws):
 loaded=original(raws)
 loaded["rc6_a14_provisioner_supplement"].OFFICIAL=None
 return loaded
m._load_verified=negative_only
m._context=forbidden
m._readonly=forbidden
try: m.acquire(Path(sys.argv[1]),Env(),{})
except ValueError as exc:
 assert str(exc)=="A14_PROVISIONER_SUPPLEMENT_OFFICIAL_SEAL_MISSING",str(exc)
else: raise AssertionError("unsealed returned")
print("NO TOKEN OR TRANSPORT")
"""
    result = _isolated(body, ROOT)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "NO TOKEN OR TRANSPORT"


@pytest.mark.parametrize("name", sorted(acquisition.PINS))
def test_exact_source_drift_fails_before_candidate_exec(tmp_path, name):
    (tmp_path/"scripts").mkdir()
    for item in acquisition.PINS:
        src = ROOT/"scripts"/(item+".py")
        shutil.copyfile(src, tmp_path/"scripts"/src.name)
    changed=tmp_path/"scripts"/(name+".py")
    changed.write_bytes(changed.read_bytes()+b"\nraise AssertionError('executed drift')\n")
    with patch.object(acquisition,"_load_verified",side_effect=AssertionError("module executed")):
        with pytest.raises(acquisition.Hold,match="SOURCE_PIN"):
            acquisition.acquire(tmp_path,{},{})


def test_symlink_source_rejected_before_import(tmp_path):
    (tmp_path/"scripts").mkdir()
    for item in acquisition.PINS:
        src=ROOT/"scripts"/(item+".py")
        (tmp_path/"scripts"/src.name).symlink_to(src)
    with patch.object(acquisition,"_load_verified",side_effect=AssertionError("module executed")):
        with pytest.raises(OSError):
            acquisition.acquire(tmp_path,{},{})


def _allowlist():
    # Deliberately synthetic geometry. Never supplied to public acquire().
    supplement=SimpleNamespace(HISTORY="a"*40,WORKFLOW=".github/workflows/ci.yml",
                              MODULE="tests/test_rc6_provisioner_private_dir.py")
    seal={"context":{"run_id":123,"candidate_sha":"b"*40,"workflow_sha":"c"*40},"artifact_id":456}
    return acquisition._endpoints(supplement,seal)


class _NoNetwork:
    def __init__(self, token):
        self.token=token
    def get(self,path):
        return self.request(path)
    def archive(self,path,size):
        return self.request(path)


def test_transport_has_exact_get_and_single_archival_endpoint():
    allowed,archive=_allowlist()
    cls=acquisition._readonly(SimpleNamespace(ReadOnly=_NoNetwork),allowed,archive)
    client=cls("dummy-not-a-real-token")
    assert len(allowed)==11
    for path in allowed:
        request=client.get(path)
        assert request.get_method()=="GET"
        assert request.full_url=="https://api.github.com"+path
    assert client.archive(archive,1).full_url=="https://api.github.com"+archive
    for path in (archive,archive+"?x=1","/repos/other/repo/actions/runs/123",
                 "/repos/mbalbo2023/Porota-trading/actions/runs/123/attempts/2",
                 "/repos/mbalbo2023/Porota-trading/actions/runs/123/artifacts?per_page=1",
                 "https://api.github.com"+archive):
        with pytest.raises(acquisition.Hold,match="API_PATH"):
            client.get(path)
    with pytest.raises(acquisition.Hold,match="API_PATH"):
        client.archive(next(iter(allowed)),1)

def test_sealed_source_denies_invalid_current_context_before_token_transport():
    body = """
from pathlib import Path
class Env(dict):
 def pop(self,*args): raise AssertionError("token read")
def forbidden(*args): raise AssertionError("transport invoked")
m._readonly=forbidden
try: m.acquire(Path(sys.argv[1]),Env(),{})
except ValueError as exc:
 assert str(exc)=="A14_PROVISIONER_ACQUISITION_HOSTED_CONTEXT",str(exc)
else: raise AssertionError("invalid context returned")
print("NO TOKEN OR TRANSPORT")
"""
    result=_isolated(body,ROOT)
    assert result.returncode==0,result.stderr
    assert result.stdout.strip()=="NO TOKEN OR TRANSPORT"
