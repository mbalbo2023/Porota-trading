"""Reproduce a runner's registry outage without contacting the registry or building twice."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/porota-predeploy-v2.yml").read_text())
STEPS = [s for job in WORKFLOW["jobs"].values() for s in job["steps"]]
PIN = "806a47f64ca083ba5729962932a9a5221cce2caf09948e20e671161835091f0c"
MANIFEST = "verified-multiarch-index"
TEST_PIN = hashlib.sha256(MANIFEST.encode()).hexdigest()
MIRROR = "mirror.gcr.io/moby/buildkit@sha256:" + TEST_PIN
PRIMARY = "docker.io/moby/buildkit@sha256:" + TEST_PIN
FAKE = """#!/bin/bash
set -eu
ref=${!#}
printf '%s %s\\n' "$1" "$ref" >> "$RUNNER_TEMP/calls"
case "$1" in
  buildx)
    [[ "$2 $3 $4" == "imagetools inspect --raw" ]] || exit 24
    [[ "$CASE" != "offline" ]] || exit 1
    if [[ "$ref" == mirror.gcr.io/* ]]; then
      [[ "$CASE" != "missing" ]] || exit 1
      if [[ "$CASE" == "wrong" ]]; then printf bad; exit 0; fi
    fi
    printf '%s' "$INDEX"
    ;;
  pull)
    if [[ "$CASE" == "throttle" && "$ref" == mirror.gcr.io/* ]]; then exit 1; fi
    [[ "$CASE" != "no_layers" ]] || exit 1
    ;;
  *) exit 55 ;;
esac
"""


class TestBuildKitOrigin(unittest.TestCase):
    def step(self):
        steps = [s for s in STEPS if s.get("id") == "buildkit_origin"]
        self.assertEqual(len(steps), 1)
        return steps[0]

    def invoke(self, case, expected, calls):
        script = self.step()["run"]
        self.assertIn("digest=" + PIN, script)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mock = root / "docker"
            mock.write_text(FAKE)
            mock.chmod(0o700)
            output = root / "outputs"
            output.touch()
            env = dict(PATH=directory + os.pathsep + os.defpath, CASE=case,
                       RUNNER_TEMP=directory, GITHUB_OUTPUT=str(output), INDEX=MANIFEST)
            result = subprocess.run(["bash", "-c", script.replace(PIN, TEST_PIN)], env=env,
                                    capture_output=True, timeout=8, cwd=root)
            self.assertEqual(result.returncode == 0, bool(expected), result.stderr)
            self.assertEqual(output.read_text(), "image=" + expected + "\n" if expected else "")
            self.assertEqual((root / "calls").read_text().splitlines(), calls)

    def test_use_verified_mirror_when_hub_is_unavailable(self):
        self.invoke("ok", MIRROR, ["buildx " + MIRROR, "pull " + MIRROR])

    def test_missing_mirror_uses_same_digest(self):
        self.invoke("missing", PRIMARY, ["buildx " + MIRROR, "buildx " + PRIMARY, "pull " + PRIMARY])

    def test_limited_layer_download_can_change_origin_only(self):
        self.invoke("throttle", PRIMARY, ["buildx " + MIRROR, "pull " + MIRROR,
                                          "buildx " + PRIMARY, "pull " + PRIMARY])

    def test_bad_manifest_cannot_fall_through(self):
        self.invoke("wrong", None, ["buildx " + MIRROR])

    def test_all_manifests_missing_stops_the_build(self):
        self.invoke("offline", None, ["buildx " + MIRROR, "buildx " + PRIMARY])

    def test_unavailable_layers_stop_the_build(self):
        self.invoke("no_layers", None, ["buildx " + MIRROR, "pull " + MIRROR,
                                         "buildx " + PRIMARY, "pull " + PRIMARY])

    def test_bind_origin_to_the_only_builder_and_keep_base_pins(self):
        step = self.step()
        setup, = [s for s in STEPS if s.get("uses", "").startswith("docker/setup-buildx-action@")]
        build, = [s for s in STEPS if s.get("uses", "").startswith("docker/build-push-action@")]
        self.assertLess(STEPS.index(step), STEPS.index(setup))
        self.assertLess(STEPS.index(setup), STEPS.index(build))
        for s in (step, setup, build):
            self.assertEqual(s["if"], "steps.impact.outputs.classification == 'APPLICATION_RELEASE'")
            self.assertNotIn("continue-on-error", s)
        self.assertEqual(setup["with"]["driver-opts"], "image=${{ steps.buildkit_origin.outputs.image }}")
        self.assertEqual(setup["with"]["buildkitd-config-inline"].splitlines(),
                         ['[registry."docker.io"]', '  mirrors = ["mirror.gcr.io"]'])
        self.assertIs(build["with"]["load"], True)
        self.assertIs(build["with"]["push"], False)
        sources = [s.split()[1] for s in (ROOT / "Dockerfile").read_text().splitlines() if s.startswith("FROM ")]
        self.assertTrue(sources)
        for ref in sources:
            self.assertRegex(ref, r"@sha256:[0-9a-f]{64}$")
