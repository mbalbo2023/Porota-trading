"""Resolve the configured PAPER dataset path without opening or bootstrapping it."""
import os
from pathlib import Path
from rc6_workspace_identity_contract import checked_path, _artifact_root_for_checked_path

DB_ENV = 'PAPER_V17_DB_PATH'
RELATIVE_DB = Path('paper_v17/observer_v17.db')
CONTAINER_DB = '/app/data/paper_v17/observer_v17.db'

def database_path(environ=None):
    env = os.environ if environ is None else environ
    # PAPER_DB_PATH pertenece a la instalación anterior: nunca es fallback.
    value = env.get(DB_ENV, '').strip()
    return checked_path(value or Path(env.get('DATA_DIR', 'data')) / RELATIVE_DB)


def artifact_root(path=None):
    target = database_path() if path is None else checked_path(path)
    return _artifact_root_for_checked_path(target)
