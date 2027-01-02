#!/usr/bin/env python3
"""Fail-closed secret hygiene scan for Git-tracked Porota source.

Stdlib-only. Findings never include the matched credential value; output is
limited to path, line and detector kind. This protects CI logs while making the
repository-level SECRET_SCAN policy executable.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

TOKEN_PATTERNS = (
    ("PRIVATE_KEY", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("GITHUB_TOKEN", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("AWS_ACCESS_KEY", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("SLACK_TOKEN", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b")),
    ("TELEGRAM_BOT_TOKEN", re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{35}\b")),
)

SENSITIVE_ASSIGNMENT = re.compile(
    r"""(?ix)
    \b(
      PPI_API_KEY|PPI_API_SECRET|TELEGRAM_BOT_TOKEN|GEMINI_API_KEY|
      ANTHROPIC_API_KEY|OPENAI_API_KEY|DIGITALOCEAN_ACCESS_TOKEN|
      DO_API_TOKEN|GITHUB_TOKEN|GH_TOKEN
    )\s*[:=]\s*["']?([^"'\s\#]+)
    """
)

PLACEHOLDER_MARKERS = (
    "ci-not-real", "not-real", "placeholder", "example", "dummy",
    "changeme", "change_me", "replace_me", "replace-me", "your_", "your-",
    "la-clave", "tu-clave", "que-generaste",
    "<", "${", "{{", "...",
)

MAX_TEXT_BYTES = 2 * 1024 * 1024

# Independently reviewed legacy-main fixture exceptions, never an arbitrary
# developer-controlled exclusion list. A full Porota scan requires the exact
# policy bytes; retirement/migration needs an explicit reviewed new pin.
LEGACY_FIXTURE_POLICY = "ops/policy/secret-scan-legacy-fixtures-v1.json"
LEGACY_FIXTURE_SHA256 = "4e7dc12726cadda8dc4ef89d6883b605a8013673d4e4d5cbb8fbf9eea60f048d"
LEGACY_FIXTURE_ORIGIN = "5116bd6a51f06c34d5d238bc8ab5fae019e026ee"
LEGACY_FIXTURE_ORIGIN_TREE = "303f21ea304929bf3fdae3e903a46b1ecbe157f9"

COLON_ASSIGNMENT_SUFFIXES = {
    ".env", ".yml", ".yaml", ".json", ".toml", ".ini", ".cfg", ".conf",
}


def _looks_like_code_expression(value: str) -> bool:
    """Reject variable/function references that are not literal credential values."""
    value = value.strip()
    return (
        "(" in value
        or value.startswith(("os.", "sys.", "Path(", "_"))
        or value in {"None", "True", "False"}
    )


def _token_false_positive(kind: str, line: str, start: int, end: int) -> bool:
    if kind != "TELEGRAM_BOT_TOKEN":
        return False
    before = line[:start]
    after = line[end:]
    # Git ref syntax such as 20260907:module_name.py can resemble a bot token.
    return bool(
        ("git show" in before or "origin/" in before)
        and re.match(r"\.(?:py|yml|yaml|json|md|sh)\b", after)
    )


def is_placeholder(value: str) -> bool:
    normalized = value.strip().lower()
    if not normalized:
        return True
    if normalized in {"0", "none", "null", "false", "true"}:
        return True
    return any(marker in normalized for marker in PLACEHOLDER_MARKERS)


def scan_text(path: str, text: str) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []
    suffix = Path(path).suffix.lower()
    for line_no, line in enumerate(text.splitlines(), 1):
        for kind, pattern in TOKEN_PATTERNS:
            for token_match in pattern.finditer(line):
                if _token_false_positive(
                    kind, line, token_match.start(), token_match.end()
                ):
                    continue
                findings.append({"path": path, "line": line_no, "kind": kind})
        for match in SENSITIVE_ASSIGNMENT.finditer(line):
            variable, value = match.group(1), match.group(2)
            matched_text = match.group(0)
            # Colon-style assignments are meaningful in config formats, not
            # arbitrary prose/code such as "Sin GEMINI_API_KEY: ...".
            if ":" in matched_text and "=" not in matched_text:
                if suffix not in COLON_ASSIGNMENT_SUFFIXES:
                    continue
            if is_placeholder(value) or _looks_like_code_expression(value):
                continue
            findings.append({
                "path": path,
                "line": line_no,
                "kind": "SENSITIVE_ASSIGNMENT",
                "variable": variable.upper(),
            })
    return findings


def tracked_files(repo_root: Path) -> list[str]:
    out = subprocess.check_output(
        ["git", "-C", str(repo_root), "ls-files", "-z"],
        text=False,
    )
    return sorted(x.decode("utf-8") for x in out.split(b"\0") if x)


def _finding_key(finding: dict[str, object]) -> tuple:
    return finding["line"], finding["kind"], finding.get("variable")


def _policy_finding(path: str, kind: str) -> dict[str, object]:
    return {"path": path, "line": 1, "kind": kind}


def _legacy_fixtures(repo_root: Path, *, required: bool) -> dict[str, dict]:
    path = repo_root / LEGACY_FIXTURE_POLICY
    if not path.exists() and not path.is_symlink() and not required:
        # A caller scanning explicitly listed standalone files gets the raw
        # detector, not exceptions. Full Porota scans require the policy.
        return {}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_TEXT_BYTES:
        raise ValueError("LEGACY_FIXTURE_POLICY_INVALID")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != LEGACY_FIXTURE_SHA256:
        raise ValueError("LEGACY_FIXTURE_POLICY_INVALID")
    policy = json.loads(raw)
    if (policy.get("schema") != "rc6.secret-scan-legacy-fixtures.v1"
            or policy.get("origin_commit") != LEGACY_FIXTURE_ORIGIN
            or policy.get("origin_tree") != LEGACY_FIXTURE_ORIGIN_TREE):
        raise ValueError("LEGACY_FIXTURE_POLICY_INVALID")
    fixtures = {}
    for fixture in policy["fixtures"]:
        rel = fixture["path"]
        if (not rel.startswith("tests/") or Path(rel).suffix != ".py"
                or ".." in Path(rel).parts or rel in fixtures
                or not re.fullmatch(r"[a-f0-9]{64}", fixture["sha256"])
                or not fixture["reason"] or not fixture["findings"]):
            raise ValueError("LEGACY_FIXTURE_POLICY_INVALID")
        keys = [_finding_key(f) for f in fixture["findings"]]
        if len(keys) != len(set(keys)):
            raise ValueError("LEGACY_FIXTURE_POLICY_INVALID")
        fixtures[rel] = fixture
    return fixtures


# Independently pinned, single source-only migration of the existing R334
# fixture. The existing policy and historical exception bytes remain exact.
# The long raw test payload is unchanged; only its pytest display ID differs.
_R334_FIXTURE_PATH = "tests/test_rc6_r334_root_env_genesis.py"
_R334_FIXTURE_PRE = "5bdb3a6b6435d2ab73f420eaa5f87a2a01697ee9fb8824022d70bcdae27f0f5c"
_R334_FIXTURE_POST = "6171a5b900d1f42aae7742b847aa8c586df31e0352ff6f60d71313c0a0ad5e98"
_R334_PARAM_PRE = b" b'x' * 65537,"
_R334_PARAM_POST = b" pytest.param(b'x' * 65537, id='oversized-source-65537-bytes'),"


def _fixture_bytes_match(rel: str, raw: bytes, reviewed_sha256: str) -> bool:
    digest = hashlib.sha256(raw).hexdigest()
    if digest == reviewed_sha256:
        return True
    # No generic successor list, digest supplied by source, or credential
    # exception. Accept precisely the independently pinned postimage, with
    # exactly one literal replacement recovering the old immutable hash.
    if (rel != _R334_FIXTURE_PATH or reviewed_sha256 != _R334_FIXTURE_PRE
            or digest != _R334_FIXTURE_POST or raw.count(_R334_PARAM_POST) != 1):
        return False
    original = raw.replace(_R334_PARAM_POST, _R334_PARAM_PRE, 1)
    return hashlib.sha256(original).hexdigest() == reviewed_sha256


def scan_repository(repo_root: Path, paths: list[str] | None = None) -> dict:
    findings: list[dict[str, object]] = []
    exempted = 0
    scanned = 0
    skipped_binary_or_large = 0
    try:
        fixtures = _legacy_fixtures(repo_root, required=paths is None)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        # Do not include exception text or untrusted policy content in CI logs.
        fixtures = {}
        findings.append(_policy_finding(LEGACY_FIXTURE_POLICY, "LEGACY_FIXTURE_POLICY_INVALID"))
    requested = paths if paths is not None else tracked_files(repo_root)
    if paths is None:
        if LEGACY_FIXTURE_POLICY not in requested and fixtures:
            # Never grant exemptions based on an untracked policy.
            findings.append(_policy_finding(LEGACY_FIXTURE_POLICY, "LEGACY_FIXTURE_POLICY_INVALID"))
            fixtures = {}
        for rel in sorted(fixtures.keys() - set(requested)):
            findings.append(_policy_finding(rel, "LEGACY_FIXTURE_CONTENT_DRIFT"))
    for rel in requested:
        path = repo_root / rel
        fixture = fixtures.get(rel)
        if fixture is not None and (path.is_symlink() or not path.is_file()):
            findings.append(_policy_finding(rel, "LEGACY_FIXTURE_CONTENT_DRIFT"))
            continue
        if not path.is_file():
            continue
        try:
            if path.stat().st_size > MAX_TEXT_BYTES:
                if fixture is not None:
                    findings.append(_policy_finding(rel, "LEGACY_FIXTURE_CONTENT_DRIFT"))
                skipped_binary_or_large += 1
                continue
            raw = path.read_bytes()
            if b"\0" in raw:
                if fixture is not None:
                    findings.append(_policy_finding(rel, "LEGACY_FIXTURE_CONTENT_DRIFT"))
                skipped_binary_or_large += 1
                continue
            text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            if fixture is not None:
                findings.append(_policy_finding(rel, "LEGACY_FIXTURE_CONTENT_DRIFT"))
            skipped_binary_or_large += 1
            continue
        scanned += 1
        detected = scan_text(rel, text)
        if fixture is not None:
            if not _fixture_bytes_match(rel, raw, fixture["sha256"]):
                findings.append(_policy_finding(rel, "LEGACY_FIXTURE_CONTENT_DRIFT"))
                # Every byte outside the one exact reviewed migration revokes
                # all exceptions in this file.
            else:
                expected = Counter(_finding_key(f) for f in fixture["findings"])
                observed = Counter(_finding_key(f) for f in detected)
                if any(observed[key] < count for key, count in expected.items()):
                    # A changed detector must not silently erase the proof.
                    findings.append(_policy_finding(rel, "LEGACY_FIXTURE_FINDINGS_DRIFT"))
                else:
                    remaining = []
                    for finding in detected:
                        key = _finding_key(finding)
                        if expected[key]:
                            expected[key] -= 1
                            exempted += 1
                        else:
                            remaining.append(finding)
                    detected = remaining
        findings.extend(detected)
    return {
        "schema_version": 1,
        "status": "GREEN" if not findings else "FAILED",
        "scanned_text_files": scanned,
        "skipped_binary_or_large": skipped_binary_or_large,
        "reviewed_legacy_fixture_findings": exempted,
        "findings": findings,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-root", default=".")
    args = ap.parse_args()
    result = scan_repository(Path(args.repo_root).resolve())
    print(json.dumps(result, indent=2, sort_keys=True))
    if result["status"] == "GREEN":
        print("POROTA_SECRET_SCAN=GREEN")
        return 0
    print("POROTA_SECRET_SCAN=FAILED", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
