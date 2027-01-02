"""Separate current orchestration from the immutable sealed-member consumer."""
import ast
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import rc6_a14_provisioner_observer as observer
from scripts import rc6_a14_provisioner_supplement as supplement
from scripts import rc6_ci_source_product as source


ROOT = Path(__file__).resolve().parents[1]


def context():
    # Synthetic identity only, never an acquired seal or authorized route.
    return supplement.checked_context("a" * 40, "b" * 40, "c" * 40, "pull_request",
                                      supplement.JOB, 123, 1)


def test_consumer_never_reenters_producer_or_ci_orchestration():
    module = ast.parse(Path(supplement.__file__).read_text())
    imports = {alias.name for node in ast.walk(module)
               if isinstance(node, (ast.Import, ast.ImportFrom))
               for alias in node.names}
    assert not imports.intersection({"rc6_a14_provisioner_observer", "rc6_ci_source_product",
                                     "rc6_a14_canonical_route", "rc6_ci_parallel_runner"})
    assert not hasattr(supplement, "observe")
    assert not hasattr(supplement, "_verify_historical")
    # Source-only producer has no alternate consumer authority. Its imported
    # reducer and context validator are the exact same consumer functions.
    assert observer.checked_context is supplement.checked_context
    assert observer.reduce_observation is supplement.reduce_observation
    assert observer.make_observation is supplement.make_observation
    assert observer._checked_private is supplement._checked_private


def test_current_observer_denies_preflight_before_historical_or_child(monkeypatch):
    def deny(*args):
        assert args == (ROOT, "a" * 40, "b" * 40)
        raise source.SourceProductRed("SOURCE_PRODUCT_CONTEXT_UNVERIFIED")

    def unexpected(*args, **kwargs):
        pytest.fail("observer must not execute without actual preflight")

    monkeypatch.setattr(source, "preflight", deny)
    monkeypatch.setattr(observer, "_verify_historical", unexpected)
    monkeypatch.setattr(observer.subprocess, "run", unexpected)
    with pytest.raises(source.SourceProductRed, match="SOURCE_PRODUCT_CONTEXT_UNVERIFIED"):
        observer.observe(context())


def test_current_observer_rejects_wrong_historical_root_before_git(tmp_path):
    with pytest.raises(supplement.Hold, match="A14_PROVISIONER_SUPPLEMENT_HISTORICAL_ROOT"):
        observer._verify_historical(tmp_path / "wrong", tmp_path)


def test_current_observer_cli_preserves_typed_hold_without_raw_output(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [
        "observer", "--source", "a" * 40, "--tree", "b" * 40,
        "--workflow-sha", "c" * 40, "--event", "pull_request",
        "--job", supplement.JOB, "--run-id", "123", "--attempt", "1",
    ])
    def deny(ctx):
        assert ctx == context()
        raise supplement.Hold("internal private fixture detail")
    monkeypatch.setattr(observer, "observe", deny)
    # Existing CLI deliberately sets umask; do not change the test process's
    # umask permanently when invoking main directly.
    import os
    prior = os.umask(0o077)
    try:
        assert observer.main() == 1
    finally:
        os.umask(prior)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "A14_PROVISIONER_SUPPLEMENT=HOLD|runtime=NO_VERIFICADO\n"


def test_stale_current_consumer_cli_fails_closed():
    result = subprocess.run(
        [sys.executable, "-B", "-m", "scripts.rc6_a14_provisioner_supplement"],
        cwd=ROOT, capture_output=True, text=True, check=False, timeout=10,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "A14_PROVISIONER_SUPPLEMENT=HOLD|runtime=NO_VERIFICADO\n"
