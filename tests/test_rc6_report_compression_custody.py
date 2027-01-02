"""Compression may publish a verified copy, never change either original."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import gzip
import os

from rc6_report_retention import compress_verified


class ReportCompressionCustody(TestCase):
    def test_same_path_and_hardlink_cannot_truncate_source(self):
        for alias in (False, True):
            with self.subTest(hardlink=alias), TemporaryDirectory() as d:
                root = Path(d)
                source = root / "source.json"
                source.write_bytes(b"valuable original report" * 500)
                original = source.read_bytes()
                destination = source
                if alias:
                    destination = root / "copy.gz"
                    os.link(source, destination)
                with self.assertRaises(ValueError):
                    compress_verified(source, destination)
                self.assertEqual(source.read_bytes(), original)
                self.assertEqual(destination.read_bytes(), original)

    def test_source_and_destination_alias_rejected_without_mutation(self):
        for alias_source in (False, True):
            with self.subTest(alias_source=alias_source), TemporaryDirectory() as d:
                root = Path(d)
                source = root / "source.json"
                source.write_bytes(b"source bytes")
                alias = root / "alias"
                target = root / "old.gz"
                target.write_bytes(b"other original")
                if alias_source:
                    alias.symlink_to(source)
                    call = (alias, root / "new.gz")
                else:
                    alias.symlink_to(target)
                    call = (source, alias)
                with self.assertRaises(ValueError):
                    compress_verified(*call)
                self.assertEqual(source.read_bytes(), b"source bytes")
                self.assertEqual(target.read_bytes(), b"other original")
                self.assertTrue(alias.is_symlink())

    def test_existing_unrelated_archive_is_never_replaced(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            source = root / "source.json"
            source.write_bytes(b"original")
            destination = root / "previous.gz"
            with gzip.open(destination, "wb") as output:
                output.write(b"other historical content")
            old = destination.read_bytes()
            with self.assertRaises(ValueError):
                compress_verified(source, destination)
            self.assertEqual(destination.read_bytes(), old)
            self.assertEqual(source.read_bytes(), b"original")

    def test_exact_new_archive_and_idempotent_verified_existing(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            source = root / "source.json"
            source.write_bytes(b"original" * 2000)
            destination = root / "archives" / "new.gz"
            first = compress_verified(source, destination)
            raw = destination.read_bytes()
            second = compress_verified(source, destination)
            self.assertTrue(first["verified"] and second["verified"])
            self.assertEqual(first["source_sha256"], first["restored_sha256"])
            self.assertEqual(first["source_sha256"], second["source_sha256"])
            self.assertEqual(gzip.decompress(raw), source.read_bytes())
            self.assertEqual(destination.read_bytes(), raw)

    def test_interrupted_stage_never_publishes_partial_copy(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            source = root / "source.json"
            source.write_bytes(b"valuable original" * 100)
            destination = root / "new.gz"
            with patch("gzip.GzipFile.write", side_effect=OSError("fault-injected")):
                with self.assertRaises(OSError):
                    compress_verified(source, destination)
            self.assertEqual(source.read_bytes(), b"valuable original" * 100)
            self.assertFalse(destination.exists())
            self.assertEqual(list(root.iterdir()), [source])
