"""Retired legacy module: deny old callers without accessing services or data.

The former implementation and its observations remain in Git history. This
compatibility boundary provides no operational provider, thread, database,
environment, notification, or network path. It cannot assert physical absence.
"""

WATCH_ENABLED = False
_RETIREMENT = "RC6_RETIRED_PROVIDER_WATCH_DISABLED"


def _deny():
    raise RuntimeError(_RETIREMENT)


def registrar_respuesta(endpoint, respuesta, notifier=None):
    _deny()


def check_pypi(notifier=None):
    _deny()


def check_docs(notifier=None):
    _deny()


def check_all(notifier=None):
    _deny()


def cambios_recientes(limite=20):
    _deny()


class PPIAPIWatcher:
    def __init__(self, notifier=None):
        pass

    def start(self):
        _deny()

    def stop(self):
        # No thread or other resource was created.
        return None


if __name__ == "__main__":
    raise SystemExit(_RETIREMENT)
