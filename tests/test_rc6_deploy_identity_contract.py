"""Factual source provenance must retain strict installed identity without campaign."""
from datetime import datetime, timezone
import json

from rc6_deploy_identity_contract import DEPLOY_REF, bind_deploy


def test_exact_deployed_binding_and_negative_identity_controls(tmp_path):
    path = tmp_path / DEPLOY_REF
    path.parent.mkdir()
    now = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)
    exact = {'validation_status': 'VALIDATED_RUNTIME', 'deployment_backend': 'ROOTLESS_SPLIT',
             'candidate_sha': 'a' * 40, 'candidate_tree_sha': 'b' * 40, 'deployment_sha': 'c' * 40,
             'image_id': 'sha256:' + 'd' * 64, 'download_receipt_sha256': 'e' * 64,
             'recorded_at': '2026-12-27T11:00:00+00:00'}
    def observe(value):
        path.write_text(json.dumps(value))
        return bind_deploy(tmp_path, build=exact['candidate_sha'], tree=exact['candidate_tree_sha'], now=now)
    assert observe(exact) == exact
    for key, value in [('validation_status', 'DESPLEGADO'), ('deployment_backend', 'LEGACY'),
                       ('candidate_sha', 'f' * 40), ('candidate_tree_sha', 'f' * 40),
                       ('deployment_sha', 'invalid'), ('image_id', ''), ('download_receipt_sha256', 'invalid'),
                       ('recorded_at', '2026-12-27T12:01:00+00:00')]:
        assert observe({**exact, key: value}) == {}
