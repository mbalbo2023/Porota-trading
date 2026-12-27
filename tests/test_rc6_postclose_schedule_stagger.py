from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _timer(name: str) -> str:
    return (REPO / "systemd" / name).read_text(encoding="utf-8")


def test_postclose_heavy_jobs_are_staggered_out_of_old_cluster():
    snapshot = _timer("porota-snapshot-postclose-rc6.timer")
    # The report follows the source publication floor and still finishes its
    # scheduling slot before the 35/42/50-minute introspection chain.
    assert "17:23:00 America/Argentina/Buenos_Aires" in snapshot
    assert "18:23:00 America/Argentina/Buenos_Aires" in snapshot
    assert "*:35:00" in _timer("porota-introspection-rc6.timer")
    assert "*:42:00" in _timer("porota-introspection-publish-rc6.timer")
    assert "*:50:00" in _timer("porota-runtime-evidence-rc6.timer")


def test_introspection_chain_remains_ordered():
    collect = _timer("porota-introspection-rc6.timer")
    publish = _timer("porota-introspection-publish-rc6.timer")
    runtime = _timer("porota-runtime-evidence-rc6.timer")
    assert "*:35:00" in collect
    assert "*:42:00" in publish
    assert "*:50:00" in runtime


def test_dashboard_describes_installed_cadence_without_changing_timers():
    from de_scheduler_catalog_hf6 import SYSTEMD_DESCRIPTIONS
    for unit, clock, description in (
        ("porota-introspection-rc6.timer", "*:35:00", "minuto 35"),
        ("porota-introspection-publish-rc6.timer", "*:42:00", "minuto 42"),
        ("porota-scheduler-export-rc6.timer", "OnUnitActiveSec=5min", "cada cinco minutos"),
    ):
        assert clock in _timer(unit)
        assert description in SYSTEMD_DESCRIPTIONS[unit]
