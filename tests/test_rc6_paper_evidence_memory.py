"""Direct bounded PAPER storage evidence survives experimental worker retirement."""
import tracemalloc
import pytest
from rc6_paper_evidence_files import EvidenceFiles, EvidencePayloadLimit

def test_large_paper_checkpoint_streams_envelope_without_raw_copies(tmp_path):
    payload = {"rows": ["x" * 4096] * 2048, "mode": "OBSERVE_ONLY"}
    with EvidenceFiles(tmp_path / "streamed", payload_limit=12 * 1024**2) as files:
        tracemalloc.start()
        try:
            files.write("checkpoint.json.gz", payload)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < 4 * 1024**2
        assert files.read("checkpoint.json.gz") == payload

def test_payload_limit_exposes_only_bounded_filename_role_and_size(tmp_path):
    with EvidenceFiles(tmp_path / "small", payload_limit=128) as files:
        with pytest.raises(EvidencePayloadLimit) as error:
            files.write("latest.json.gz", {"secret": "DO_NOT_PUBLISH" * 12})
        assert error.value.evidence_file == "latest.json.gz"
        assert error.value.measured_bytes > error.value.limit_bytes == 128
        assert "DO_NOT_PUBLISH" not in str(error.value)
        assert not (files.root / "latest.json.gz").exists()


def test_evidence_capacity_rejection_keeps_verified_target(tmp_path):
    from rc6_paper_evidence_files import EvidenceCapacityReached
    with EvidenceFiles(tmp_path / "quota", maximum_bytes=512) as files:
        files.write("latest.json", {"value": "verified"})
        target = files.path("latest.json")
        before = target.read_bytes()
        with pytest.raises(EvidenceCapacityReached, match="PAPER_EVIDENCE_CAPACITY_REACHED"):
            files.write("latest.json", {"value": "a" * 1024})
        assert target.read_bytes() == before
        assert files.read("latest.json") == {"value": "verified"}
        assert sorted(path.name for path in files.root.iterdir()) == ["latest.json", "writer.lock"]


def test_retention_never_evicts_on_untyped_error_even_with_same_reason(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from rc6_paper_selection_measurements import retain_live_receipt
    import rc6_paper_selection_measurements as measurements
    monkeypatch.setattr(measurements.shutil, "disk_usage", lambda path: SimpleNamespace(free=20*1024**3))
    with EvidenceFiles(tmp_path / "receipts") as files:
        with EvidenceFiles(files.root / "live-receipts-0") as archive:
            archive.write("quarter-00.json.gz", {"verified": True})
            older = archive.path("quarter-00.json.gz")
            before = older.read_bytes()
        original_write = EvidenceFiles.write
        def fail(self, name, payload, **kwargs):
            if name == "quarter-48.json.gz":
                raise ValueError("PAPER_EVIDENCE_CAPACITY_REACHED")
            return original_write(self, name, payload, **kwargs)
        monkeypatch.setattr(EvidenceFiles, "write", fail)
        with pytest.raises(ValueError, match="PAPER_EVIDENCE_CAPACITY_REACHED"):
            retain_live_receipt(files, {"as_of":"2026-12-07T12:00:00+00:00", "phase":"OPEN", "engines":{}},
                                "f"*64, "a"*40, "b"*40)
        assert older.read_bytes() == before
