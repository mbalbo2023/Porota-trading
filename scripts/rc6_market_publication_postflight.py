"""Verify the published fix through the installed observer image on the Droplet."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pwd
import re
import sys


ROOT = Path("/opt/porota-trading")
SCHEMA = "rc6.market-publication-postflight.v1"
OBSERVER_CHECK = """
import io
import json
import unittest
import iol_shadow_collector_rc6
import iol_shadow_observation_rc6
from scripts import rc6_full_universe_evidence
from rc6_market_publication import publish_market_json

assert iol_shadow_collector_rc6._atomic_json is publish_market_json
assert iol_shadow_observation_rc6._write_atomic is publish_market_json
assert rc6_full_universe_evidence.atomic is publish_market_json
tests = unittest.TestLoader().discover("/app/tests", pattern="test_rc6_market_publication.py")
result = unittest.TextTestRunner(stream=io.StringIO()).run(tests)
print(json.dumps({"writers": 3, "regressions": result.testsRun,
                  "passed": result.wasSuccessful() and result.testsRun == 3 and not result.skipped}))
"""


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def audit(source, tree, image, product, attempt):
    uid = os.getuid()
    account = pwd.getpwuid(uid)
    require(uid == os.geteuid() == 1000 and account.pw_name == "porotaadmin"
            and all(re.fullmatch(r"[0-9a-f]{40}", v) for v in (source, tree, product)),
            "POSTFLIGHT_IDENTITY_INVALID")
    installed = Path(account.pw_dir) / ".local/state/porota-rc6/releases" / source / "source"
    require(not any(p.is_symlink() for p in (installed, *installed.parents))
            and installed.is_dir() and installed.stat().st_uid == uid and not installed.stat().st_mode & 0o022,
            "POSTFLIGHT_INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0, str(installed))
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, database_snapshot, read_release_state, runtime_roles
    from scripts.porota_rootless_jobs import scheduler_lock

    identity = Identity.current()
    host = Host(ROOT, identity)
    pin = dict(source_sha=source, source_tree=tree, image_id=image, deployment_sha=product, attempt=attempt)
    with scheduler_lock(identity):
        current, _ = read_release_state(identity)
        require(all(current.get(k) == v for k, v in pin.items()) and host.boundary() == current["daemon_id"]
                and all(host.check_role(current, role)["State"]["Running"] for role in runtime_roles(current))
                and database_snapshot(ROOT / DB_RELATIVE) == current["database"],
                "POSTFLIGHT_RUNTIME_UNVERIFIED")
        result = host.docker.command_result(
            "container", "exec", current["roles"]["observer"],
            "python", "-B", "-c", OBSERVER_CHECK, timeout=30)
        require(result.returncode == 0 and len(result.stdout) <= 4096, "POSTFLIGHT_WRITERS_EXEC_FAILED")
        receipt = json.loads(result.stdout)
        require(receipt == {"writers": 3, "regressions": 3, "passed": True}, "POSTFLIGHT_WRITERS_FAILED")
        latest, _ = read_release_state(identity)
        require(current == latest and database_snapshot(ROOT / DB_RELATIVE) == latest["database"],
                "POSTFLIGHT_RUNTIME_CHANGED")
    return {**pin, **receipt, "schema": SCHEMA, "state": "VALIDADO_RUNTIME", "synthetic_inputs": True,
            "observed_at_utc": datetime.now(timezone.utc).isoformat(),
            "real_orders_sent": latest["database"]["real_orders_sent"]}


if __name__ == "__main__":
    try:
        print(json.dumps(audit(*sys.argv[1:]), sort_keys=True))
    except Exception as error:
        reason = str(error)
        print(json.dumps({"schema": SCHEMA, "state": "NO_VERIFICADO", "reason":
                          reason if re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", reason) else type(error).__name__}))
        raise SystemExit(1)
