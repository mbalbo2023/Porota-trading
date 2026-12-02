"""Find and authenticate the physical receipt for the approved merge before accessing the host."""
from pathlib import Path
from tempfile import NamedTemporaryFile
import json
import subprocess
import sys
import time

from postdeploy_guard import seal, read_pin

REPOSITORY = "mbalbo2023/Porota-trading"
OWNER = "mbalbo2023"
BRANCH = "deploy/rc6-pr69-isolated-20260915"
WORKFLOW = "porota-deploy-v2-promote.yml"
PRODUCT = "104f1572e9598a79a36c1cb7839a49bb7b078666"
SOURCE = "9cc003d5f195a9040d8428d6353d89af53c20fd2"
TREE = "f0aef16e8aee80c0c29afcdc78c1a955072d3643"


def api(endpoint):
    return json.loads(subprocess.check_output(["gh", "api", f"repos/{REPOSITORY}/{endpoint}"], timeout=40))


def find_receipt(runs):
    matches = [r for r in runs if r["head_sha"] == PRODUCT and r["head_branch"] == BRANCH
               and r["event"] == "workflow_dispatch" and r["path"] == ".github/workflows/" + WORKFLOW
               and r["actor"]["login"] == OWNER and r["triggering_actor"]["login"] == OWNER]
    if len(matches) > 1:
        raise ValueError("MULTIPLE_PROMOTIONS_FOR_THIS_MERGE")
    if not matches or matches[0]["status"] != "completed":
        return None
    run = matches[0]
    rid, attempt = int(run["id"]), int(run["run_attempt"])
    artifacts = api(f"actions/runs/{rid}/artifacts?per_page=100")["artifacts"]
    items = [a for a in artifacts if a["name"] == f"porota-runtime-{rid}-{attempt}" and a["expired"] is False]
    if len(items) != 1:
        raise ValueError("CANONICAL_PROMOTION_PHYSICAL_ARTIFACT_MISSING")
    return rid, attempt, items[0]


def resolve(folder, pin):
    deadline = time.monotonic() + 35 * 60
    endpoint = f"actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&head_sha={PRODUCT}&per_page=30"
    while time.monotonic() < deadline:
        item = find_receipt(api(endpoint)["workflow_runs"])
        if item:
            break
        print("Esperando el recibo físico del único Promote V2 de este merge.", flush=True)
        time.sleep(30)
    else:
        raise ValueError("PROMOTE_FOR_EXACT_MERGE_NOT_OBSERVED_BEFORE_TIMEOUT")
    rid, attempt, meta = item
    archive = folder / "physical.zip"
    with archive.open("wb") as out:
        subprocess.run(["gh", "api", f"repos/{REPOSITORY}/actions/artifacts/{meta['id']}/zip"],
                       stdout=out, check=True, timeout=90)
    metadata = folder / "physical-metadata.json"
    metadata.write_text(json.dumps(meta))
    with NamedTemporaryFile(dir=folder) as temp:
        first_pin = Path(temp.name)
        seal(archive, metadata, first_pin)
        coords = read_pin(first_pin)
        if (coords["deployment_sha"], coords["source_sha"], coords["source_tree"], coords["attempt"]) != (
                PRODUCT, SOURCE, TREE, f"{rid}-{attempt}"):
            raise ValueError("PROMOTION_IS_FOR_ANOTHER_RELEASE")
        pin.write_bytes(first_pin.read_bytes())
    print(f"Promote {rid}, intento {attempt}, artefacto {meta['id']}, digest {coords['zip_sha256']}", flush=True)


if __name__ == "__main__":
    resolve(Path(sys.argv[1]), Path(sys.argv[2]))
