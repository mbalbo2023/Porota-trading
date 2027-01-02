"""Read-only exact-tree duplicate CI diagnostic. Never grants release authority.

The input is an evidence snapshot, not an authenticated API session. A future
protected-main gate must acquire and recheck all evidence itself and be
separately approved. This module deliberately cannot skip any tests.
"""
from __future__ import annotations

from scripts import rc6_managed_release as managed


class TreeEquivalenceHold(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise TreeEquivalenceHold('TREE_EQUIVALENCE_' + reason)


class SnapshotJobs:
    def __init__(self, rows, run_id):
        self.rows, self.run_id = rows, run_id

    def get(self, path):
        require(path == f'/actions/runs/{self.run_id}/attempts/1/jobs?per_page=100', 'JOB_COORDINATES')
        return self.rows


def analyze(snapshot):
    """Check complete evidence, returning a non-authorizing diagnostic only."""
    try:
        return _analyze(snapshot)
    except TreeEquivalenceHold:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, managed.ManagedHold):
        raise TreeEquivalenceHold('TREE_EQUIVALENCE_EVIDENCE_INVALID') from None


def _analyze(s):
    require(type(s) is dict and set(s) == {'branch', 'main_commit', 'head_commit',
            'pr', 'associated_pr_numbers', 'workflow', 'workflow_blobs', 'run', 'attempt', 'jobs',
            'source_receipt'}, 'SNAPSHOT')
    pr, branch, main, head = (s[k] for k in ('pr', 'branch', 'main_commit', 'head_commit'))
    main_sha, head_sha, tree = main['sha'], head['sha'], main['tree']['sha']
    base_sha = pr['base']['sha']
    require(all(managed._sha(x) for x in (main_sha, head_sha, base_sha, tree)) and
            main_sha != head_sha and head['tree']['sha'] == tree,
            'TREE_MISMATCH')
    require(branch['name'] == 'main' and branch['protected'] is True and
            branch['commit']['sha'] == main_sha, 'PROTECTED_MAIN')
    require(managed._id(pr['number']) and type(s['associated_pr_numbers']) is list and
            len(s['associated_pr_numbers']) == 1 and managed._id(s['associated_pr_numbers'][0]) and
            s['associated_pr_numbers'] == [pr['number']] and
            pr['merged'] is True and pr['state'] == 'closed' and pr['draft'] is False and
            pr['merge_commit_sha'] == main_sha and pr['head']['sha'] == head_sha and
            pr['base']['ref'] == 'main' and managed._repo(pr['base']['repo']) and
            managed._repo(pr['head']['repo']) and type(pr['head']['ref']) is str and
            bool(pr['head']['ref']) and pr['head']['ref'] != 'main', 'PR_IDENTITY')
    require(type(main['parents']) is list and len(main['parents']) in (1, 2) and
            main['parents'][0]['sha'] == base_sha and
            (len(main['parents']) == 1 or main['parents'][1]['sha'] == head_sha), 'MERGE_PARENT')
    created, merged = managed._timestamp(pr['created_at']), managed._timestamp(pr['merged_at'])
    require(created < merged, 'PR_WINDOW')
    workflow, blobs = s['workflow'], s['workflow_blobs']
    require(managed._id(workflow['id']) and workflow['name'] == managed.CI_NAME and
            workflow['path'] == managed.CI_PATH and workflow['state'] == 'active' and
            type(blobs) is dict and set(blobs) == {'base', 'head', 'main'} and
            all(managed._sha(x) for x in blobs.values()) and len(set(blobs.values())) == 1,
            'WORKFLOW_CHANGED')
    run, attempt = s['run'], s['attempt']
    run_id = run['id']
    require(managed._id(run_id), 'RUN_ID')
    for row in (run, attempt):
        require(managed._id(row['id']) and row['id'] == run_id and type(row['run_attempt']) is int and row['run_attempt'] == 1 and
                managed._id(row['workflow_id']) and row['workflow_id'] == workflow['id'] and row['name'] == managed.CI_NAME and
                row['path'] == managed.CI_PATH and row['event'] == 'pull_request' and
                row['head_sha'] == head_sha and row['head_branch'] == pr['head']['ref'] and
                managed._repo(row['repository']) and managed._repo(row['head_repository']) and
                row['status'] == 'completed' and row['conclusion'] == 'success', 'RUN_IDENTITY')
        pull_requests = row['pull_requests']
        require(type(pull_requests) is list and (not pull_requests or
                (len(pull_requests) == 1 and pull_requests[0]['number'] == pr['number'] and
                 pull_requests[0]['head']['sha'] == head_sha)), 'RUN_PR_ASSOCIATION')
    first, last = managed._timestamp(run['run_started_at']), managed._timestamp(run['updated_at'])
    require(all(run[key] == attempt[key] for key in ('created_at', 'run_started_at', 'updated_at')) and
            created <= managed._timestamp(run['created_at']) <= first <= last <= merged,
            'RUN_WINDOW')
    # This is a PR diagnostic, not protected-main admission. Its complete
    # exact job roster includes the draft-only observations; those may be
    # successful or skipped, while every required primary job must succeed.
    pr_observations = managed.CI_OBSERVATIONS | managed.CI_PUSH_SKIPPED_OBSERVATIONS
    jobs, _ = managed._jobs(SnapshotJobs(s['jobs'], run_id), run_id, head_sha,
                            managed.CI_REQUIRED, pr_observations, (first, last))
    summary_name = 'Repository tests / application when present'
    require(all(managed._timestamp(jobs[name]['completed_at']) <=
                managed._timestamp(jobs[summary_name]['started_at'])
                for name in managed.CI_REQUIRED if name != summary_name), 'SUMMARY_ORDER')
    receipt = s['source_receipt']
    require(type(receipt) is dict and receipt['schema'] == 'rc6.source-product-regression.v1' and
            receipt['status'] == 'SOURCE_ONLY_GREEN' and receipt['source_sha'] == head_sha and
            receipt['source_tree_sha'] == tree and receipt['artifact_admission'] is False and
            receipt['automatic_go'] is False and receipt['image'] == 'NOT_BUILT' and
            receipt['artifact'] == 'NOT_CREATED' and receipt['runtime'] == 'NO_VERIFICADO' and
            all(type(receipt[k]) is int and receipt[k] == 0 for k in ('failures', 'errors', 'skipped')) and
            all(type(receipt[k]) is int and receipt[k] > 0 for k in ('discovered', 'executed', 'active', 'archive')) and
            receipt['discovered'] == receipt['executed'] == receipt['active'] + receipt['archive'] and
            type(receipt['retired_testcases']) is int and receipt['retired_testcases'] >= 0 and
            type(receipt['globally_discovered']) is int and
            receipt['globally_discovered'] == receipt['discovered'] + receipt['retired_testcases'] and
            all(managed._digest('sha256:' + receipt[k]) for k in ('collection_sha256', 'junit_sha256')),
            'SOURCE_RECEIPT')
    return {'schema': 'rc6.ci.tree-equivalence-diagnostic.v1',
            'status': 'EXACT_DUPLICATE_SOURCE_TREE_OBSERVED', 'pr_number': pr['number'],
            'main_sha': main_sha, 'pr_head_sha': head_sha, 'tree_sha': tree,
            'pr_ci_run_id': run_id, 'source_tests': receipt['executed'],
            'source_product_seconds': (managed._timestamp(jobs[managed.PRODUCT]['completed_at']) -
                                        managed._timestamp(jobs[managed.PRODUCT]['started_at'])).total_seconds(),
            'snapshot_only': True, 'authenticated_acquisition': False,
            'main_ci_required': True, 'skip_tests': False, 'automatic_go': False,
            'artifact_admission': False, 'runtime_authority': False}
