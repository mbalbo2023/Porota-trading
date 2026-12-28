from pathlib import Path

import yaml


WORKFLOW = Path(".github/workflows/porota-predeploy-v2.yml").read_text(encoding="utf-8")


def test_frozen_artifact_is_exported_only_after_paper_safety():
    paper = WORKFLOW.index("- name: PAPER safety source gate")
    export = WORKFLOW.index("- name: Export frozen candidate artifacts")
    assert paper < export


def test_frozen_artifact_uses_exact_pr_head_and_cannot_be_skipped():
    assert "ref: ${{ env.CANDIDATE_SHA }}" in WORKFLOW
    assert "CANDIDATE_SHA: ${{ github.event.pull_request.head.sha }}" in WORKFLOW
    assert "docker save \"$IMAGE\" | gzip -1 > /tmp/porota-predeploy-image.tar.gz" in WORKFLOW
    assert "porota-deploy-bundle-v2.tgz" in WORKFLOW

    export = WORKFLOW.index("- name: Export frozen candidate artifacts")
    contract = WORKFLOW.index("- name: Frozen candidate fail-closed contract")
    upload = WORKFLOW.index("- name: Upload predeploy evidence")
    export_step = WORKFLOW[export:contract]
    contract_step = WORKFLOW[contract:upload]
    assert "if:" not in export_step
    assert "if:" not in contract_step


def test_pr_events_cannot_trigger_predeploy_and_bridge_is_held():
    assert "workflow_dispatch:" in WORKFLOW
    assert "pull_request:" not in WORKFLOW
    workflow = yaml.safe_load(WORKFLOW)
    assert set(workflow[True]) == {'workflow_dispatch'}  # PyYAML treats "on" as bool.
    jobs = workflow['jobs']
    # Preserve the exact source authority boundary after the reviewed managed transition.
    admission = (
        "github.repository == 'mbalbo2023/Porota-trading'",
        "github.repository_id == '1338680554'",
        "github.ref == 'refs/heads/main'",
        "github.ref_protected == true",
        "github.event_name == 'workflow_dispatch'",
        "github.actor == 'mbalbo2023'",
        "github.triggering_actor == 'mbalbo2023'",
        "github.actor_id == '151845499'",
        "github.run_attempt == 1",
        "inputs.candidate_sha == github.sha",
    )
    expected = ' && '.join(admission)
    assert jobs['admit']['if'] == '${{ ' + expected + ' }}'
    assert jobs['artifact-gate']['if'] == '${{ ' + expected + " && needs.admit.result == 'success' }}"
    assert jobs['artifact-gate']['needs'] == 'admit'
    assert jobs['artifact-gate']['env']['MANAGED_CI_RECEIPT'] == '${{ needs.admit.outputs.receipt }}'
    assert jobs['artifact-gate']['env']['CANDIDATE_SHA'] == '${{ inputs.candidate_sha }}'
    control = next(step for step in jobs['admit']['steps'] if step.get('id') == 'control')
    assert 'python3 -B -m scripts.rc6_managed_release control' in control['run']
    assert jobs['release-evidence-required']['needs'] == ['admit', 'artifact-gate']


def test_governed_pytest_isolated_from_runner_entrypoints():
    assert WORKFLOW.count(
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest"
    ) == 3
    assert WORKFLOW.index("- name: Fast host-transition incident replay") < WORKFLOW.index(
        "- name: Governed automatic test discovery and execution"
    )
