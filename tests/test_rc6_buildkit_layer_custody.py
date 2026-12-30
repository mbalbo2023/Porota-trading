"""BuildKit reuse cannot change exact artifact identity or dependency guards."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def test_candidate_identity_after_invariant_runtime_layers_but_before_payload():
    source = (ROOT / "Dockerfile").read_text()
    runtime = source.rsplit("\nFROM ", 1)[1]
    identity = 'ARG POROTA_BUILD_SHA=""\nARG POROTA_CANDIDATE_TREE_SHA=""\nENV POROTA_BUILD_SHA=${POROTA_BUILD_SHA} \\\n    POROTA_CANDIDATE_TREE_SHA=${POROTA_CANDIDATE_TREE_SHA}'
    assert source.count(identity) == 1
    before, after = runtime.split(identity)
    assert "POROTA_BUILD_SHA" not in before and "POROTA_CANDIDATE_TREE_SHA" not in before
    assert "COPY --from=rc6-dependencies-build /usr/local/lib/python3.12/site-packages/ /usr/local/lib/python3.12/site-packages/" in before
    assert "COPY --from=rc6-dependencies-build /usr/local/bin/ /usr/local/bin/" in before
    assert "RUNTIME_PYTHON_VERSION_MISMATCH" in before and "RUNTIME_SOABI_MISMATCH" in before
    assert "RUNTIME_COMPILER_PRESENT" in before and "RUNTIME_BYTECODE_PRESENT" in before
    assert after.index("COPY --chown=1000:1000 . .") < after.index("RUN --network=none python -B scripts/porota_dependency_wheelhouse.py verify && pip check")
    assert "NATIVE_JSON_BOUND_REQUIRED" in after and "CONTEXT_PAYLOAD_BYTES_CHANGED" in after
    assert after.index("verify_context_payloads(Path(") < after.index("USER botuser")
    assert len(re.findall(r"(?m)^ARG POROTA_(?:BUILD_SHA|CANDIDATE_TREE_SHA)=", source)) == 2


def test_exact_release_build_config_keeps_one_local_immutable_image():
    from scripts import rc6_workflow_authority_guard as guard
    doc = guard._yaml(ROOT / ".github/workflows/porota-predeploy-v2.yml")
    guard._managed_role("EXACT_PREDEPLOY", doc)
    steps = doc["jobs"]["artifact-gate"]["steps"]
    builds = [s for s in steps if s.get("uses", "").startswith("docker/build-push-action@")]
    assert len(builds) == 1
    opts = builds[0]["with"]
    assert opts["load"] is True and opts["push"] is False
    assert "POROTA_BUILD_SHA=${{ env.CANDIDATE_SHA }}" in opts["build-args"]
    assert "POROTA_CANDIDATE_TREE_SHA=${{ env.CANDIDATE_TREE_SHA }}" in opts["build-args"]
    assert any(s["name"] == "Test code and actual PAPER HTTP behavior on the same image" for s in steps)
    assert any(s["name"] == "Export and validate the immutable release" for s in steps)
    assert any(s["name"] == "Upload one validated artifact" for s in steps)
