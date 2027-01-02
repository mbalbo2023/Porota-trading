"""Managed protected-main release provenance; no host action or legacy fallback.

The selected trust boundary is authenticated GitHub REST, the reviewed exact
protected main checkout and immutable artifact bytes. It is not proof of an
external six-role signer/ledger, droplet custody, or runtime success.
"""
from __future__ import annotations

import argparse
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import zipfile

from scripts import porota_actions_release as prior
from scripts import porota_release as release
from scripts import rc6_configured_promote_evidence as archive
from scripts import rc6_dual_suite_plan as dual
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

REPO = prior.REPOSITORY
REPO_ID = 1338680554
OWNER = 'mbalbo2023'
OWNER_ID = 151845499
PREFIX = '/repos/' + REPO
CI_PATH = '.github/workflows/ci.yml'
CI_NAME = 'CI — Porota Trading'
PREDEPLOY_PATH = prior.WORKFLOW
PREDEPLOY_NAME = 'Porota Predeploy V2'
PROMOTION_PATH = '.github/workflows/porota-deploy-v2-promote-production.yml'
PROMOTION_NAME = 'Porota Deploy V2 Promote'
MAX_ARCHIVE = 12 * 1024**3
MAX_EXTRACTED = 16 * 1024**3
ADMIT = 'Managed protected-main CI admission'
PRODUCT = 'Isolated source product regression (no release artifact)'
CONTROL = 'Independent current and historical control regression'
SELECTOR = 'V3 exact immutable V2 and current selector witness (source only)'
ARTIFACT_GATE = 'Exact artifact predeploy gate'
UPLOAD = 'Upload one validated artifact'
CI_REQUIRED = {
    'Infrastructure preflight': ('Checkout', 'Validate repository safety', 'Verify exact tracked source credential policy'),
    PRODUCT: ('Checkout exact candidate source', 'Identify exact application source scope',
              'Setup locked source regression Python', 'Acquire exact authenticated historical product source evidence',
              'Execute exact source product quorum in isolated hosted runner'),
    CONTROL: ('Checkout exact candidate source for control tests', 'Identify exact application source scope',
              'Checkout immutable historical control tests for application-tree transition',
              'Setup control-plane Python 3.11', 'Acquire exact authenticated historical control source evidence',
              'Validate pinned control-plane dependencies',
              'Install pinned control-plane test dependencies', 'Compile control-plane code',
              'Validate the held workflow catalogue and documentation authority', 'Run discovered control-plane tests',
              'Record scope of this result'),
    SELECTOR: ('Checkout exact .rc6-v3-current-control', 'Checkout exact .rc6-v3-immutable-v2',
               'Select reviewed Python', 'Install pinned control dependencies',
               'Run both exact source fixture partitions', 'Preserve sanitized non-authorizing selector witness'),
    'Repository tests / application when present': ('Require independent source regression quorum',),
}
CI_OBSERVATIONS = frozenset(('Observe control dependency bytes only (HOLD)',
                             'Observe stock Ubuntu 26.04 runner capabilities only (HOLD)'))
# These observations are constrained to the exact draft pull_request by their
# reviewed job predicates. They must never run on the protected-main push
# whose completed CI result authorizes managed release admission.
CI_PUSH_SKIPPED_OBSERVATIONS = frozenset(('Observe V3 legacy product routes only (HOLD)',
    'Observe V3 legacy control routes only (HOLD)', 'Authenticate prior exact V3 route diagnostics (HOLD)',
    'Observe supplemental provisioner history only (HOLD)'))
PREDEPLOY_REQUIRED = {
    ADMIT: ('Verify exact protected-main CI quorum',),
    ARTIFACT_GATE: ('Build candidate exactly once', 'Test code and actual PAPER HTTP behavior on the same image',
                    'Export and validate the immutable release', UPLOAD, 'Record release identity'),
    'RC6 required release evidence (offhost)': ('Require the evidence appropriate to the verified change',),
}


class ManagedHold(ValueError):
    """Fixed public reason, never remote response, credentials or private bytes."""


def require(ok, reason):
    if not ok:
        raise ManagedHold('MANAGED_RELEASE_' + reason)


def _id(value): return type(value) is int and 0 < value < 2**63


def _sha(value):
    return type(value) is str and re.fullmatch(r'[0-9a-f]{40}', value) is not None and any(c != '0' for c in value)


def _digest(value):
    return type(value) is str and re.fullmatch(r'sha256:[0-9a-f]{64}', value) is not None and any(c != '0' for c in value[7:])


def _bytes_digest(raw): return hashlib.sha256(raw).hexdigest()


def _timestamp(value): return rest._utc_timestamp(value, 'MANAGED_RELEASE_TIMESTAMP')


def _repo(row):
    return type(row) is dict and row.get('full_name') == REPO and type(row.get('id')) is int and row['id'] == REPO_ID


def _owner(row):
    return type(row) is dict and row.get('login') == OWNER and type(row.get('id')) is int and row['id'] == OWNER_ID


def _git(repository, *args):
    return subprocess.check_output(['git', '-C', str(repository), *args], stderr=subprocess.DEVNULL)


def _checkout(repository, source):
    require(_sha(source), 'SOURCE_SHA')
    repo = Path(repository).resolve(strict=True)
    require(_git(repo, 'rev-parse', 'HEAD').decode().strip() == source and
            not _git(repo, 'status', '--porcelain', '--untracked-files=all').strip(), 'CHECKOUT')
    tree = _git(repo, 'rev-parse', 'HEAD^{tree}').decode().strip()
    require(_sha(tree), 'SOURCE_TREE')
    return repo, tree


class _Capture:
    def __init__(self, client):
        self.client = client
        self.rows = {}

    def get(self, path, *, volatile=False):
        full = PREFIX + path
        row = self.client.get_json(full)
        require(type(row) is dict and path not in self.rows, 'REST_RESPONSE')
        # An in-progress admit run's updated_at can legitimately change; its
        # immutable identity and status must not. All completed data are fixed.
        value = self._pin(row, volatile)
        self.rows[path] = (volatile, value)
        return row

    @staticmethod
    def _pin(row, volatile):
        if volatile:
            row = {k: row.get(k) for k in ('id', 'run_attempt', 'workflow_id', 'head_sha', 'head_branch',
                   'name', 'path', 'event', 'status', 'conclusion', 'repository', 'head_repository',
                   'actor', 'triggering_actor', 'created_at', 'run_started_at')}
        return dual.canonical_digest(row)

    def reobserve(self):
        for path, (volatile, pin) in self.rows.items():
            row = self.client.get_json(PREFIX + path)
            require(type(row) is dict and self._pin(row, volatile) == pin, 'REST_DRIFT')


def _main(capture, repository, source, tree):
    branch = capture.get('/branches/main')
    require(branch.get('name') == 'main' and branch.get('protected') is True and
            type(branch.get('commit')) is dict and branch['commit'].get('sha') == source, 'PROTECTED_MAIN')
    commit = capture.get('/git/commits/' + source)
    require(commit.get('sha') == source and type(commit.get('tree')) is dict and
            commit['tree'].get('sha') == tree, 'REMOTE_TREE')
    require(_checkout(repository, source)[1] == tree, 'CHECKOUT_DRIFT')


def _workflow(capture, repository, source, path, name):
    row = capture.get('/actions/workflows/' + path.rsplit('/', 1)[-1])
    require(_id(row.get('id')) and row.get('name') == name and row.get('path') == path and
            row.get('state') == 'active', 'WORKFLOW_IDENTITY')
    raw = dual._contents_bytes(capture.get('/contents/' + path + '?ref=' + source), path)
    require(raw == _git(repository, 'show', source + ':' + path), 'WORKFLOW_SOURCE')
    return row['id']


def _run(capture, *, run_id, workflow_id, source, path, name, event, completed):
    require(_id(run_id), 'RUN_ID')
    prefix = '/actions/runs/' + str(run_id)
    rows = (capture.get(prefix, volatile=not completed), capture.get(prefix + '/attempts/1', volatile=not completed))
    for row in rows:
        require(type(row.get('id')) is int and row['id'] == run_id and
                type(row.get('run_attempt')) is int and row['run_attempt'] == 1 and
                type(row.get('workflow_id')) is int and row['workflow_id'] == workflow_id and
                row.get('head_sha') == source and row.get('head_branch') == 'main' and
                row.get('name') == name and row.get('event') == event and
                rest._workflow_path_exact(row.get('path'), path, branch='main', sha=source) and
                _repo(row.get('repository')) and _repo(row.get('head_repository')) and
                row.get('status') == ('completed' if completed else 'in_progress') and
                'conclusion' in row and row['conclusion'] == ('success' if completed else None), 'RUN_IDENTITY')
        if event == 'workflow_dispatch':
            require(_owner(row.get('actor')) and _owner(row.get('triggering_actor')), 'DISPATCH_ACTOR')
    run, attempt = rows
    start = _timestamp(attempt.get('run_started_at'))
    run_created = _timestamp(run.get('created_at'))
    attempt_created = _timestamp(attempt.get('created_at'))
    run_updated = _timestamp(run.get('updated_at'))
    attempt_updated = _timestamp(attempt.get('updated_at'))
    same_creation = run_created == attempt_created <= start
    # GitHub REST run 52571485919 reported an owner dispatch with run creation
    # at the shared start, but first-attempt creation exactly one second later.
    # Accept only this observed endpoint shape, never a broad clock tolerance.
    # Identity, owner, attempt, start, job windows and REST pins remain exact.
    dispatch_creation_second = (event == 'workflow_dispatch' and run_created == start
                                and attempt_created - start == timedelta(seconds=1))
    require(_timestamp(run.get('run_started_at')) == start and
            (same_creation or dispatch_creation_second) and
            run_updated >= max(start, run_created) and
            attempt_updated >= max(start, attempt_created), 'RUN_WINDOW')
    return start, attempt_updated


def _steps(job, required, began, ended):
    steps = job.get('steps')
    require(type(steps) is list and 0 < len(steps) <= 150 and
            all(type(s) is dict and type(s.get('name')) is str and _id(s.get('number')) for s in steps) and
            len({s['number'] for s in steps}) == len(steps), 'JOB_STEPS')
    previous, number = began, 0
    windows = {}
    for name in required:
        matches = [s for s in steps if s['name'] == name]
        require(len(matches) == 1, 'STEP_SET')
        s = matches[0]
        first, last = _timestamp(s.get('started_at')), _timestamp(s.get('completed_at'))
        require(s.get('status') == 'completed' and s.get('conclusion') == 'success' and
                s['number'] > number and previous <= first <= last <= ended, 'STEP_RESULT')
        windows[name] = (first, last)
        previous, number = last, s['number']
    return windows


def _jobs(capture, run_id, source, required, observations, window, *, skipped_observations=()):
    result = capture.get(f'/actions/runs/{run_id}/attempts/1/jobs?per_page=100')
    rows = result.get('jobs')
    require(not (set(required) & set(observations) or set(required) & set(skipped_observations)
                 or set(observations) & set(skipped_observations)), 'JOB_POLICY')
    names = set(required) | set(observations) | set(skipped_observations)
    require(type(rows) is list and type(result.get('total_count')) is int and
            len(rows) == result['total_count'] == len(names), 'JOB_SET')
    jobs, step_windows = {}, {}
    for row in rows:
        require(type(row) is dict and type(row.get('name')) is str and row['name'] in names and
                row['name'] not in jobs and _id(row.get('id')) and
                type(row.get('run_id')) is int and row['run_id'] == run_id and
                type(row.get('run_attempt')) is int and row['run_attempt'] == 1 and
                row.get('head_sha') == source and row.get('status') == 'completed', 'JOB_IDENTITY')
        name = row['name']
        jobs[name] = row
        if name in skipped_observations:
            require(row.get('conclusion') == 'skipped', 'OBSERVATION_JOB_RESULT')
            continue
        if name in observations:
            require(row.get('conclusion') in ('success', 'skipped'), 'OBSERVATION_JOB_RESULT')
            continue
        require(row.get('conclusion') == 'success', 'JOB_RESULT')
        began, ended = _timestamp(row.get('started_at')), _timestamp(row.get('completed_at'))
        require(window[0] <= began <= ended <= window[1], 'JOB_WINDOW')
        step_windows[name] = _steps(row, required[name], began, ended)
    require(set(jobs) == names and len({row['id'] for row in jobs.values()}) == len(names), 'JOB_SET')
    return jobs, step_windows


def _control(capture, repository, source, ci_run_id, predeploy_run_id, *, completed):
    repo, tree = _checkout(repository, source)
    require(_id(ci_run_id) and _id(predeploy_run_id) and ci_run_id != predeploy_run_id, 'RUN_COORDINATES')
    _main(capture, repo, source, tree)
    ci_id = _workflow(capture, repo, source, CI_PATH, CI_NAME)
    pd_id = _workflow(capture, repo, source, PREDEPLOY_PATH, PREDEPLOY_NAME)
    require(ci_id != pd_id, 'WORKFLOW_IDENTITY')
    ci_window = _run(capture, run_id=ci_run_id, workflow_id=ci_id, source=source,
                     path=CI_PATH, name=CI_NAME, event='push', completed=True)
    pd_window = _run(capture, run_id=predeploy_run_id, workflow_id=pd_id, source=source,
                     path=PREDEPLOY_PATH, name=PREDEPLOY_NAME, event='workflow_dispatch', completed=completed)
    require(ci_window[1] <= pd_window[0], 'CI_BEFORE_PREDEPLOY')
    jobs, _ = _jobs(capture, ci_run_id, source, CI_REQUIRED, CI_OBSERVATIONS, ci_window,
                    skipped_observations=CI_PUSH_SKIPPED_OBSERVATIONS)
    # Observations have no authority. The required summary follows all four
    # primary independent jobs, whose own exact steps succeeded.
    summary = jobs['Repository tests / application when present']
    require(all(_timestamp(jobs[name]['completed_at']) <= _timestamp(summary['started_at'])
                for name in CI_REQUIRED if name != summary['name']), 'CI_SUMMARY_ORDER')
    result = {'schema': 'rc6.managed-ci.v1', 'repository': REPO, 'source_sha': source, 'source_tree': tree,
              'ci_run_id': ci_run_id, 'ci_run_attempt': 1, 'control_job_id': jobs[CONTROL]['id'],
              'product_job_id': jobs[PRODUCT]['id'], 'predeploy_run_id': predeploy_run_id,
              'predeploy_run_attempt': 1}
    return result, pd_window


def control(*, client, repository, candidate_sha, ci_run_id, predeploy_run_id):
    """Return the exact managed admission receipt from the in-progress main Predeploy."""
    try:
        capture = _Capture(client)
        result, _ = _control(capture, repository, candidate_sha, ci_run_id, predeploy_run_id, completed=False)
        capture.reobserve()
        require(_checkout(repository, candidate_sha)[1] == result['source_tree'], 'CHECKOUT_DRIFT')
        return result
    except ManagedHold:
        raise
    except (ValueError, OSError, TypeError, KeyError, AttributeError, subprocess.CalledProcessError, OverflowError):
        raise ManagedHold('MANAGED_RELEASE_CONTROL_UNVERIFIED') from None


def _artifact(capture, result, artifact_id, artifact_digest, job, upload):
    require(_id(artifact_id) and _digest(artifact_digest), 'ARTIFACT_COORDINATES')
    run_id = result['predeploy_run_id']
    listing = capture.get(f'/actions/runs/{run_id}/artifacts?per_page=100')
    detail = capture.get('/actions/artifacts/' + str(artifact_id))
    expected = {'candidate_sha': result['source_sha'], 'run_id': run_id}
    trust = {'artifact_id': artifact_id, 'artifact_digest': artifact_digest,
             'artifact_size_bytes': detail.get('size_in_bytes'), 'topology': {'main_sha': result['source_sha']}}
    archive._artifact_metadata(expected, trust, listing, detail, job)
    size = detail.get('size_in_bytes')
    require(type(size) is int and 0 < size <= MAX_ARCHIVE, 'ARTIFACT_SIZE')
    link = detail.get('workflow_run')
    require(type(link) is dict and type(link.get('repository_id')) is int and link['repository_id'] == REPO_ID and
            type(link.get('head_repository_id')) is int and link['head_repository_id'] == REPO_ID and
            link.get('head_branch') == 'main', 'ARTIFACT_REPOSITORY')
    require(upload[0] <= _timestamp(detail.get('created_at')) <= _timestamp(detail.get('updated_at')) <= upload[1],
            'ARTIFACT_UPLOAD_WINDOW')
    return size


def _extract(snapshot, stage, repository, result, expected_digest, size):
    require(snapshot.seek(0, os.SEEK_END) == size, 'ARCHIVE_SIZE')
    snapshot.seek(0)
    require('sha256:' + hashlib.file_digest(snapshot, 'sha256').hexdigest() == expected_digest, 'ARCHIVE_DIGEST')
    snapshot.seek(0)
    expected = {'candidate_sha': result['source_sha'], 'candidate_tree_sha': result['source_tree'],
                'run_id': result['predeploy_run_id'], 'run_attempt': 1}
    with zipfile.ZipFile(snapshot) as zipped:
        # The manifest hash is measured from this same authenticated immutable
        # ZIP, not an external signer pin. Reuse the existing strict ZIP shape,
        # extraction budgets, manifest schema and member length verification.
        entries = [e for e in zipped.infolist() if e.filename == 'release.json']
        require(len(entries) == 1 and 0 < entries[0].file_size <= archive.MAX_RELEASE_JSON, 'MANIFEST_SIZE')
        with zipped.open(entries[0]) as member:
            raw = member.read(archive.MAX_RELEASE_JSON + 1)
        require(len(raw) == entries[0].file_size, 'MANIFEST_SIZE')
        require(archive._inspect_archive_manifest(zipped, expected, {'release_sha256': _bytes_digest(raw)},
                  MAX_EXTRACTED) == raw, 'MANIFEST_DRIFT')
        archive._extract_snapshot(zipped, stage)
    doc = release.verify_release(stage, expected_sha=result['source_sha'], expected_tree=result['source_tree'], repository=repository)
    require((stage/'release.json').read_bytes() == raw and doc['build_run_id'] == result['predeploy_run_id'] and
            type(doc['build_run_attempt']) is int and doc['build_run_attempt'] == 1, 'MANIFEST_RUN')
    code = release._read_json(stage/'code-tests.json')
    require(type(code.get('managed_ci')) is dict and
            dual.canonical_digest(code['managed_ci']) == dual.canonical_digest(result), 'MANAGED_CI_RECEIPT_MISMATCH')
    prior.extract_source_bundle(stage)
    return doc, _bytes_digest(raw)


def _write_exclusive(path, value):
    path = Path(path)
    raw = (json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n').encode()
    require(0 < len(raw) <= 4096, 'RECEIPT_SIZE')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        require(stream.write(raw) == len(raw), 'RECEIPT_WRITE')
        stream.flush()
        os.fsync(stream.fileno())


def acquire(*, client, repository, directory, candidate_sha, ci_run_id, predeploy_run_id,
            artifact_id, artifact_digest, promotion_run_id, promotion_run_attempt=1):
    """Authenticate exact main CI+Predeploy+artifact and stage verified bytes only."""
    try:
        require(_id(promotion_run_id) and promotion_run_id not in (ci_run_id, predeploy_run_id) and
                type(promotion_run_attempt) is int and promotion_run_attempt == 1, 'PROMOTION_RUN')
        capture = _Capture(client)
        result, pd_window = _control(capture, repository, candidate_sha, ci_run_id, predeploy_run_id, completed=True)
        promotion_workflow = _workflow(capture, repository, candidate_sha, PROMOTION_PATH, PROMOTION_NAME)
        promotion_window = _run(capture, run_id=promotion_run_id, workflow_id=promotion_workflow,
                                source=candidate_sha, path=PROMOTION_PATH, name=PROMOTION_NAME,
                                event='workflow_dispatch', completed=False)
        require(pd_window[1] <= promotion_window[0], 'PREDEPLOY_BEFORE_PROMOTION')
        jobs, windows = _jobs(capture, predeploy_run_id, candidate_sha, PREDEPLOY_REQUIRED, (), pd_window)
        order = (ADMIT, ARTIFACT_GATE, 'RC6 required release evidence (offhost)')
        require(all(_timestamp(jobs[a]['completed_at']) <= _timestamp(jobs[b]['started_at'])
                    for a, b in zip(order, order[1:])), 'PREDEPLOY_JOB_ORDER')
        size = _artifact(capture, result, artifact_id, artifact_digest, jobs[ARTIFACT_GATE], windows[ARTIFACT_GATE][UPLOAD])
        directory = Path(directory).absolute()
        parent = directory.parent
        require(directory.name == 'release', 'DESTINATION')
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = parent.lstat()
        require(parent.resolve(strict=True) == parent and stat.S_ISDIR(info.st_mode) and
                info.st_uid == os.getuid() and not info.st_mode & 0o022 and
                all(not os.path.lexists(p) for p in (directory, parent/'source', parent/'download.json')), 'DESTINATION')
        with tempfile.TemporaryDirectory(prefix='.managed-release-', dir=parent) as temp:
            stage = Path(temp)/'release'
            with tempfile.TemporaryFile(mode='w+b', dir=temp) as snapshot:
                client.download_zip_into(artifact_id, snapshot, expected_size=size, max_bytes=MAX_ARCHIVE)
                doc, manifest_sha = _extract(snapshot, stage, repository, result, artifact_digest, size)
            capture.reobserve()
            require(_checkout(repository, candidate_sha)[1] == result['source_tree'], 'CHECKOUT_DRIFT')
            receipt = {'schema': 'porota.release.download.v1', 'source_sha': candidate_sha,
                       'source_tree': result['source_tree'], 'image_id': doc['image_id'],
                       'run_id': predeploy_run_id, 'run_attempt': 1, 'artifact_id': artifact_id,
                       'artifact_digest': artifact_digest, 'deployment_sha': candidate_sha,
                       'managed_ci': result, 'release_sha256': manifest_sha,
                       'promotion_run_id': promotion_run_id, 'promotion_run_attempt': promotion_run_attempt}
            # The receipt is the final local commit marker; no partial output
            # is eligible for promotion. Existing paths never get reused.
            current = parent.lstat()
            require((current.st_dev, current.st_ino) == (info.st_dev, info.st_ino) and
                    all(not os.path.lexists(p) for p in (directory, parent/'source', parent/'download.json')), 'DESTINATION_DRIFT')
            os.rename(stage, directory)
            os.rename(Path(temp)/'source', parent/'source')
            _write_exclusive(parent/'download.json', receipt)
        return receipt
    except ManagedHold:
        raise
    except (ValueError, OSError, TypeError, KeyError, AttributeError, subprocess.CalledProcessError,
            zipfile.BadZipFile, RuntimeError, EOFError, OverflowError):
        raise ManagedHold('MANAGED_RELEASE_ACQUISITION_UNVERIFIED') from None


def _context(env, *, candidate, operation, predeploy_run_id=None):
    allowed = ('admit',) if operation == 'control' else ('admit', 'promote')
    workflow = PREDEPLOY_PATH if operation == 'control' else PROMOTION_PATH
    require(env.get('GITHUB_REPOSITORY') == REPO and env.get('GITHUB_REPOSITORY_ID') == str(REPO_ID) and
            env.get('GITHUB_REF') == 'refs/heads/main' and env.get('GITHUB_REF_PROTECTED') == 'true' and
            env.get('GITHUB_SHA') == candidate and env.get('GITHUB_EVENT_NAME') == 'workflow_dispatch' and
            env.get('GITHUB_RUN_ATTEMPT') == '1' and env.get('GITHUB_ACTOR') == OWNER and
            env.get('GITHUB_TRIGGERING_ACTOR') == OWNER and env.get('GITHUB_ACTOR_ID') == str(OWNER_ID) and
            env.get('GITHUB_JOB') in allowed and
            env.get('GITHUB_WORKFLOW_REF') == REPO + '/' + workflow + '@refs/heads/main' and
            env.get('GITHUB_WORKFLOW_SHA') == candidate and re.fullmatch(r'[1-9][0-9]*', env.get('GITHUB_RUN_ID', '')) is not None,
            'ACTION_CONTEXT')
    if predeploy_run_id is not None:
        require(env['GITHUB_RUN_ID'] == str(predeploy_run_id), 'ACTION_RUN')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='operation', required=True)
    for kind in ('control', 'acquire'):
        command = sub.add_parser(kind)
        command.add_argument('--candidate-sha', required=True)
        command.add_argument('--ci-run-id', required=True, type=int)
        command.add_argument('--predeploy-run-id', required=True, type=int)
        if kind == 'control':
            command.add_argument('--output', required=True, type=Path)
        else:
            command.add_argument('--directory', required=True, type=Path)
            command.add_argument('--artifact-id', required=True, type=int)
            command.add_argument('--artifact-digest', required=True)
    args = parser.parse_args(argv)
    try:
        _context(os.environ, candidate=args.candidate_sha, operation=args.operation,
                 predeploy_run_id=args.predeploy_run_id if args.operation == 'control' else None)
        client = rest.GitHubReadOnlyREST(os.environ.get('GH_TOKEN', ''))
        common = dict(client=client, repository=Path.cwd(), candidate_sha=args.candidate_sha,
                      ci_run_id=args.ci_run_id, predeploy_run_id=args.predeploy_run_id)
        if args.operation == 'control':
            result = control(**common)
            _write_exclusive(args.output, result)
        else:
            acquire(**common, directory=args.directory, artifact_id=args.artifact_id, artifact_digest=args.artifact_digest,
                    promotion_run_id=int(os.environ['GITHUB_RUN_ID']), promotion_run_attempt=1)
        return 0
    except ManagedHold as error:
        print(str(error))
        return 79
    except (rest.PostrunEvidenceRed, OSError, ValueError):
        print('MANAGED_RELEASE_HOLD')
        return 79


if __name__ == '__main__':
    raise SystemExit(main())
