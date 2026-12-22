"""Preserve fixed public host reasons for direct CLI / nested replay imports."""
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest

from scripts import porota_actions_host as actions
from scripts import porota_rootless_host as host
from scripts import rc6_iol_installed_replay as replay


def test_direct_script_dispatch_uses_canonical_hold_class(monkeypatch, capsys):
    fake_host = SimpleNamespace(receipt={})
    monkeypatch.setattr(host,"Host",lambda _:fake_host)
    def fail(*args):
        assert args[0] is fake_host
        raise host.docker_failure(("container","start"),"TIMEOUT")
    monkeypatch.setattr(replay,"run_host",fail)
    monkeypatch.setattr(sys,"argv",[str(Path(host.__file__)),"replay"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(Path(host.__file__)),run_name="__main__")
    assert exc.value.code==1
    assert json.loads(capsys.readouterr().out)=={
        "failure_signature":"DOCKER_COMMAND_UNAVAILABLE",
        "docker_failure":{"operation":"CONTAINER_START","result":"TIMEOUT","returncode":None}}


def test_actions_postflight_retains_only_typed_docker_error(monkeypatch):
    receipt={"failure_signature":"DOCKER_COMMAND_FAILED",
             "docker_failure":{"operation":"CONTAINER_START","result":"EXIT_NONZERO","returncode":137,
                               "private":"SECRET"},
             "raw_stderr":"SECRET"}
    monkeypatch.setattr(actions,"ssh_run",lambda *args,**kwargs:
        SimpleNamespace(returncode=1,stdout=json.dumps(receipt).encode()))
    actual=actions.installed_iol_postflight([], "/stage", {"source_sha":"a","source_tree":"b","image_id":"c"},
                                          "attempt","replay",timeout=1)
    assert actual=={"status":"NO_VERIFICADO","reason":"DOCKER_COMMAND_FAILED",
                   "docker_failure":{"operation":"CONTAINER_START","result":"EXIT_NONZERO","returncode":137}}


@pytest.mark.parametrize("operation", ["SECRET", ["MALFORMED"], None])
def test_actions_rejects_arbitrary_failure_text_and_docker_details(monkeypatch, operation):
    receipt={"failure_signature":"private command text",
             "docker_failure":{"operation":operation,"result":"TIMEOUT","returncode":None}}
    monkeypatch.setattr(actions,"ssh_run",lambda *args,**kwargs:
        SimpleNamespace(returncode=1,stdout=json.dumps(receipt).encode()))
    actual=actions.installed_iol_postflight([], "/stage", {"source_sha":"a","source_tree":"b","image_id":"c"},
                                          "attempt","replay",timeout=1)
    assert actual=={"status":"NO_VERIFICADO","reason":"INSTALLED_POSTFLIGHT_RECEIPT_UNVERIFIED"}
