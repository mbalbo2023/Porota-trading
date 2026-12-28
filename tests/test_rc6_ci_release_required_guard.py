"""R162: skipped Predeploy may not masquerade as release evidence.

OFFHOST only. This tests evidence binding, not owner GO or runtime safety.
"""

import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

import pytest
import yaml

from scripts import rc6_ci_release_required_guard as guard


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/porota-predeploy-v2.yml"
SHA = "a" * 40


def evidence(**changes):
    valid = {
        "RC6_RELEASE_REPO": guard.REPO,
        "RC6_RELEASE_BASE_REF": guard.PRODUCT,
        "RC6_RELEASE_PR_DRAFT": "false",
        "RC6_RELEASE_HEAD_SHA": SHA,
        "RC6_RELEASE_CHECKOUT_SHA": SHA,
        "RC6_RELEASE_GATE_RESULT": "success",
        "RC6_RELEASE_ARTIFACT_SHA": SHA,
        "RC6_RELEASE_ARTIFACT_NAME": f"porota-predeploy-v2-{SHA}",
        "RC6_RELEASE_ARTIFACT_ID": "13272023016",
        "RC6_RELEASE_ARTIFACT_DIGEST": "b" * 64,
    }
    valid.update(changes)
    return valid


def test_exact_ci_evidence_is_non_authoritative():
    receipt = guard.verify(evidence())
    assert receipt["candidate_sha"] == SHA
    assert receipt["artifact_id"] == 13272023016
    assert receipt["artifact_digest"] == "b" * 64
    assert receipt["status"] == "REQUIRED_EXACT_ARTIFACT_CI_EVIDENCE_PRESENT"
    for field in ("artifact_contents_verified_by_this_guard", "owner_go_verified",
                  "runtime_verified", "automatic_go", "auto_merge", "auto_deploy",
                  "auto_trade"):
        assert receipt[field] is False, field


@pytest.mark.parametrize("result", [
    "skipped", "failure", "cancelled", "neutral", "timed_out",
    "action_required", "", "SUCCESS",
])
def test_skipped_failure_cancelled_or_missing_is_red(result):
    with pytest.raises(guard.RequiredReleaseEvidenceRed):
        guard.verify(evidence(RC6_RELEASE_GATE_RESULT=result))


@pytest.mark.parametrize("draft", ["true", "", "TRUE", "False", "1"])
def test_draft_never_uses_prior_successful_artifact(draft):
    with pytest.raises(guard.RequiredReleaseEvidenceRed):
        guard.verify(evidence(RC6_RELEASE_PR_DRAFT=draft))


@pytest.mark.parametrize("variant", [
    {"RC6_RELEASE_REPO": "fork/Porota-trading"},
    {"RC6_RELEASE_BASE_REF": "main"},
    {"RC6_RELEASE_HEAD_SHA": "c" * 40},
    {"RC6_RELEASE_HEAD_SHA": "A" * 40},
    {"RC6_RELEASE_HEAD_SHA": "a" * 39},
    {"RC6_RELEASE_CHECKOUT_SHA": "c" * 40},
    {"RC6_RELEASE_ARTIFACT_SHA": "c" * 40},
    {"RC6_RELEASE_ARTIFACT_NAME": "porota-predeploy-v2-" + "c" * 40},
    {"RC6_RELEASE_ARTIFACT_ID": ""},
    {"RC6_RELEASE_ARTIFACT_ID": "0"},
    {"RC6_RELEASE_ARTIFACT_ID": "01"},
    {"RC6_RELEASE_ARTIFACT_ID": "-1"},
    {"RC6_RELEASE_ARTIFACT_ID": "1" * 18},
    {"RC6_RELEASE_ARTIFACT_DIGEST": ""},
    {"RC6_RELEASE_ARTIFACT_DIGEST": "b" * 63},
    {"RC6_RELEASE_ARTIFACT_DIGEST": "z" * 64},
    {"RC6_RELEASE_ARTIFACT_DIGEST": "B" * 64},
])
def test_exact_identity_and_same_run_outputs_are_required(variant):
    with pytest.raises(guard.RequiredReleaseEvidenceRed):
        guard.verify(evidence(**variant))


@pytest.mark.parametrize("variant", [
    None, [], {**evidence(), "raw_log": "SECRET"},
    {key: value for key, value in evidence().items()
     if key != "RC6_RELEASE_ARTIFACT_DIGEST"},
    evidence(RC6_RELEASE_ARTIFACT_ID=True),
])
def test_untrusted_values_and_fields_do_not_escape_guard(variant):
    with pytest.raises(guard.RequiredReleaseEvidenceRed, match="RC6_REQUIRED_RELEASE_EVIDENCE_RED"):
        guard.verify(variant)


def test_cli_red_is_sanitized_and_no_go():
    stdout, stderr = io.StringIO(), io.StringIO()
    with patch.dict(os.environ, evidence(), clear=True), \
            contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        assert guard.main() == 0
    assert "automatic_go=NO" in stdout.getvalue()
    assert stderr.getvalue() == ""

    stdout, stderr = io.StringIO(), io.StringIO()
    with patch.dict(os.environ, evidence(RC6_RELEASE_ARTIFACT_ID="SECRET-CANNOT-ECHO"),
                    clear=True), contextlib.redirect_stdout(stdout), \
            contextlib.redirect_stderr(stderr):
        assert guard.main() == 2
    assert "RC6_REQUIRED_RELEASE_EVIDENCE=RED" in stderr.getvalue()
    assert "SECRET-CANNOT-ECHO" not in stderr.getvalue()
    assert stdout.getvalue() == ""


def test_untrusted_candidate_script_cannot_be_release_authority():
    with tempfile.TemporaryDirectory() as directory:
        poisoned = Path(directory) / "pr-head/scripts/rc6_ci_release_required_guard.py"
        poisoned.parent.mkdir(parents=True)
        poisoned.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
        env = {**os.environ, **evidence(RC6_RELEASE_GATE_RESULT="skipped")}
        forged = subprocess.run([sys.executable, "-I", str(poisoned)],
                                env=env, capture_output=True, text=True, check=False)
        assert forged.returncode == 0
        trusted = subprocess.run([sys.executable, "-I", str(Path(guard.__file__).resolve())],
                                 env=env, capture_output=True, text=True, check=False)
        assert trusted.returncode == 2
        assert "automatic_go=NO" in trusted.stderr


def test_required_job_fails_closed_even_when_artifact_gate_is_skipped():
    # The old R162 Python helper remains tested above for historical exact CI
    # evidence. The governed V2 workflow now binds same-job output identities
    # directly, and explicitly distinguishes DOCUMENTATION_ONLY from release.
    # Never regress to validating historical data or a prior artifact.
    workflow = yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert workflow["on"]["pull_request"]["branches"] == [guard.PRODUCT]
    assert workflow["permissions"] == {"contents": "read"}
    artifact = workflow["jobs"]["artifact-gate"]
    assert "github.event.pull_request.draft == false" in artifact["if"]
    assert "head.repo.full_name == github.repository" in artifact["if"]
    assert artifact["env"]["CANDIDATE_SHA"] == "${{ github.event.pull_request.head.sha }}"
    assert artifact["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"
    assert artifact["outputs"] == {
        "candidate_sha": "${{ steps.impact.outputs.head_sha }}",
        "base_sha": "${{ steps.impact.outputs.base_sha }}",
        "classification": "${{ steps.impact.outputs.classification }}",
        "documentation_validated": "${{ steps.impact.outputs.documentation_validated }}",
        "artifact_id": "${{ steps.upload.outputs.artifact-id }}",
        "artifact_digest": "${{ steps.upload.outputs.artifact-digest }}",
    }
    steps = artifact["steps"]
    def position(name):
        return next(i for i, step in enumerate(steps) if step["name"] == name)
    checkout = steps[position("Checkout exact candidate")]
    assert checkout["with"]["ref"] == "${{ env.CANDIDATE_SHA }}"
    assert checkout["with"]["persist-credentials"] == "false"
    impact = steps[position("Classify the exact base and candidate trees")]
    assert impact["id"] == "impact"
    assert '--base-sha "$BASE_SHA"' in impact["run"]
    assert '--head-sha "$CANDIDATE_SHA"' in impact["run"]
    build, code, export, upload = (
        position("Build candidate exactly once"),
        position("Test code and actual PAPER HTTP behavior on the same image"),
        position("Export and validate the immutable release"),
        position("Upload one validated artifact"))
    assert position("Classify the exact base and candidate trees") < build < code < export < upload
    release_condition = "steps.impact.outputs.classification == 'APPLICATION_RELEASE'"
    # Default success() dependency + application classification only.
    # A skipped/red/cancelled test cannot export or upload a release.
    for i in (build, code, export, upload):
        assert steps[i]["if"] == release_condition
        assert "continue-on-error" not in steps[i]
    assert "continue-on-error" not in artifact
    assert steps[build]["with"]["load"] == "true"
    command = steps[code]["run"]
    assert 'test "$code_result" -eq 0' in command
    assert 'test "$functional_result" -eq 0' in command
    assert '.executed == .collected' in command
    assert """test "$(docker inspect -f '{{.State.ExitCode}}|{{.State.OOMKilled}}' "$code")" = '0|false'""" in command
    # Preserve the cleanup security contract under the current lifecycle.
    assert 'trap cleanup EXIT' in command
    assert 'for cid in "${OWNED_CIDS[@]}"; do' in command
    assert 'if ! owned "$cid"; then rc=1; continue; fi' in command
    assert 'porota.ci_run' in command and '$IMAGE_ID|$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT' in command
    assert 'owned "$cid" && docker rm' in command
    assert 'docker image rm' not in command and 'docker system prune' not in command
    assert 'exit "$rc"' in command
    assert steps[upload]["id"] == "upload"
    assert steps[upload]["uses"] == "actions/upload-artifact@v4"
    assert steps[upload]["with"]["name"] == "porota-predeploy-v2-${{ env.CANDIDATE_SHA }}"
    assert steps[upload]["with"]["if-no-files-found"] == "error"

    required = workflow["jobs"]["release-evidence-required"]
    assert required["needs"] == "artifact-gate"
    assert required["if"] == "${{ always() }}"
    assert "continue-on-error" not in required
    assert required["timeout-minutes"] == "2"
    check, = required["steps"]
    assert "uses" not in check and "continue-on-error" not in check
    assert check["env"] == {
        "RESULT": "${{ needs.artifact-gate.result }}",
        "SOURCE_SHA": "${{ needs.artifact-gate.outputs.candidate_sha }}",
        "EXPECTED_SHA": "${{ github.event.pull_request.head.sha }}",
        "BASE_SHA": "${{ needs.artifact-gate.outputs.base_sha }}",
        "EXPECTED_BASE_SHA": "${{ github.event.pull_request.base.sha }}",
        "CLASSIFICATION": "${{ needs.artifact-gate.outputs.classification }}",
        "DOCUMENTATION_VALIDATED": "${{ needs.artifact-gate.outputs.documentation_validated }}",
        "ARTIFACT_ID": "${{ needs.artifact-gate.outputs.artifact_id }}",
        "ARTIFACT_DIGEST": "${{ needs.artifact-gate.outputs.artifact_digest }}",
    }


def _live_required_shell(**changes):
    workflow = yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    command = workflow["jobs"]["release-evidence-required"]["steps"][0]["run"]
    env = {"PATH": os.environ["PATH"], "ADMISSION_RESULT": "success",
           "RESULT": "success", "SOURCE_SHA": SHA,
           "EXPECTED_SHA": SHA, "BASE_SHA": "c"*40, "EXPECTED_BASE_SHA": "c"*40,
           "CLASSIFICATION": "APPLICATION_RELEASE", "DOCUMENTATION_VALIDATED": "false",
           "ARTIFACT_ID": "1234", "ARTIFACT_DIGEST": "sha256:" + "b"*64}
    env.update(changes)
    return subprocess.run(["bash", "--noprofile", "--norc", "-c", command],
                          env=env, capture_output=True, text=True, timeout=5)


@pytest.mark.parametrize("changes", [
    {"ADMISSION_RESULT": "failure"}, {"ADMISSION_RESULT": "cancelled"},
    {"ADMISSION_RESULT": "skipped"}, {"ADMISSION_RESULT": ""},
    {"ADMISSION_RESULT": "SUCCESS"},
    {"RESULT": "failure"}, {"RESULT": "cancelled"}, {"RESULT": "skipped"},
    {"RESULT": ""}, {"RESULT": "SUCCESS"},
    {"SOURCE_SHA": "d"*40}, {"BASE_SHA": "d"*40},
    {"ARTIFACT_ID": ""}, {"ARTIFACT_ID": "0"}, {"ARTIFACT_ID": "01"},
    {"ARTIFACT_DIGEST": ""}, {"ARTIFACT_DIGEST": "sha256:" + "b"*63},
    {"ARTIFACT_DIGEST": "sha256:" + "G"*64},
    {"CLASSIFICATION": ""}, {"CLASSIFICATION": "UNKNOWN"},
    {"DOCUMENTATION_VALIDATED": "true"},
    {"CLASSIFICATION": "DOCUMENTATION_ONLY", "DOCUMENTATION_VALIDATED": "true"},
    {"CLASSIFICATION": "DOCUMENTATION_ONLY", "DOCUMENTATION_VALIDATED": "false",
     "ARTIFACT_ID": "", "ARTIFACT_DIGEST": ""},
])
def test_live_required_shell_rejects_missing_stale_or_failed_release_evidence(changes):
    process = _live_required_shell(**changes)
    assert process.returncode != 0
    assert "RELEASE_VALIDATED=" not in process.stdout
    assert "DOCUMENTATION_ONLY=validated" not in process.stdout


def test_live_required_shell_accepts_only_correct_classification_evidence():
    application = _live_required_shell()
    assert application.returncode == 0
    assert "RELEASE_VALIDATED=code+functional+immutable_bytes|host=NO_VERIFICADO" in application.stdout
    docs = _live_required_shell(CLASSIFICATION="DOCUMENTATION_ONLY", DOCUMENTATION_VALIDATED="true",
                                ARTIFACT_ID="", ARTIFACT_DIGEST="")
    assert docs.returncode == 0
    assert "DOCUMENTATION_ONLY=validated|image=NOT_BUILT|artifact=NOT_CREATED|runtime=NO_VERIFICADO" in docs.stdout
    assert "RELEASE_VALIDATED=" not in docs.stdout
