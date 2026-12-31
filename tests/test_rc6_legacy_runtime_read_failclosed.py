"""Legacy dashboard read status may not turn malformed state into healthy."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import bb_runtime_status as runtime


class LegacyRuntimeReadFailClosed(unittest.TestCase):
    def test_nonfinite_and_future_heartbeat_cannot_appear_alive(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory) / "state.json"
            with patch.object(runtime, "BOT_RUNTIME_STATE_PATH", str(p)), patch.object(runtime.time, "time", return_value=1000.0), patch.object(runtime, "BOT_HEARTBEAT_STALE_SECONDS", 120):
                for stamp in (float("nan"), float("inf"), float("-inf"), 1001.0, "2030-01-01T00:00:00+00:00", True):
                    with self.subTest(stamp=stamp):
                        p.write_text(json.dumps({"state": "RUNNING", "updated_at": stamp}))
                        self.assertIsNone(runtime.age_seconds(stamp))
                        result = runtime.read_bot_state()
                        self.assertFalse(result["alive"])
                        self.assertEqual(result["state"], "STALE")

    def test_valid_fresh_stale_and_explicit_stopped(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory) / "state.json"
            with patch.object(runtime, "BOT_RUNTIME_STATE_PATH", str(p)), patch.object(runtime.time, "time", return_value=1000.0), patch.object(runtime, "BOT_HEARTBEAT_STALE_SECONDS", 120):
                for stamp, state, alive in ((998.0, "RUNNING", True), ("1970-01-01T00:16:40+00:00", "RUNNING", True), (1.0, "RUNNING", False), (999.0, "STOPPED", False)):
                    with self.subTest(stamp=stamp, state=state):
                        p.write_text(json.dumps({"state": state, "updated_at": stamp}))
                        self.assertIs(runtime.read_bot_state()["alive"], alive)

    def test_corrupt_configuration_is_unknown_not_exception_or_false(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory) / "config.json"
            with patch.object(runtime, "CONFIG_PRESENCE_PATH", str(p)):
                for value in ([], None, 4, "invalid", {"schema": True, "configured": {"X": True}}, {"schema": 1, "configured": {"X": 1}}):
                    with self.subTest(value=value):
                        p.write_text(json.dumps(value))
                        self.assertEqual(runtime.read_config_presence(), {})
                p.write_text(json.dumps({"schema": 1, "configured": {"X": True, "Y": False}}))
                self.assertEqual(runtime.read_config_presence()["configured"], {"X": True, "Y": False})
