import json
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from rc6_market_publication import publish_market_json


class MarketPublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = self.root / "market.json"
        publish_market_json(self.target, {"version": "válida", "n": 1})

    def staging(self):
        return list(self.root.glob(".rc6-publication-*.tmp"))

    def test_failure_keeps_last_publication_and_releases_staging(self):
        with self.assertRaises(TypeError):
            publish_market_json(self.target, {"unserializable": object()})
        with patch("rc6_market_publication.os.replace", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                publish_market_json(self.target, {"n": 2})
        self.assertEqual(self.target.read_text(encoding="utf-8"), '{"n":1,"version":"válida"}\n')
        self.assertEqual(self.staging(), [])
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o644)

    def test_repeated_abrupt_exits_reuse_one_slot(self):
        crash = """
import os
from pathlib import Path
import sys
import rc6_market_publication as publication
publication.os.replace = lambda *args, **kwargs: os._exit(71)
publication.publish_market_json(Path(sys.argv[1]), {"n": 2})
"""
        unrelated = self.root / "unrelated.tmp"
        unrelated.write_text("keep", encoding="utf-8")
        for _ in range(3):
            result = subprocess.run([sys.executable, "-B", "-c", crash, str(self.target)],
                                    timeout=10, check=False)
            self.assertEqual(result.returncode, 71)
            self.assertEqual(len(self.staging()), 1)
            self.assertEqual(json.loads(self.target.read_text())["n"], 1)
        publish_market_json(self.target, {"n": 3})
        self.assertEqual(json.loads(self.target.read_text()), {"n": 3})
        self.assertEqual(self.staging(), [])
        self.assertEqual(unrelated.read_text(), "keep")

    def test_live_writers_in_separate_processes_do_not_unlink_each_others_stage(self):
        writer = """
from pathlib import Path
import sys
from rc6_market_publication import publish_market_json
for _ in range(4):
    publish_market_json(Path(sys.argv[1]), {"worker": sys.argv[2]})
"""
        children = [subprocess.Popen([sys.executable, "-B", "-c", writer, str(self.target), str(index)])
                    for index in range(3)]
        try:
            for child in children:
                self.assertEqual(child.wait(timeout=10), 0)
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.wait()
        self.assertIn(json.loads(self.target.read_text())["worker"], ("0", "1", "2"))
        self.assertEqual(self.staging(), [])
