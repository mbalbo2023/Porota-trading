#!/usr/bin/env python3
"""Skip image work only for an exact, validated Markdown-only Git diff."""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
from urllib.parse import unquote, urlsplit

try:
    from scripts.porota_testing_scope import require_release_tree
except ModuleNotFoundError:
    from porota_testing_scope import require_release_tree


def _git(repository, *arguments):
    try:
        return subprocess.check_output(['git', '-C', str(repository), *arguments],
                                       stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        raise ValueError('IMPACT_GIT_QUERY_FAILED') from None


def _document_links(text):
    """Check file destinations in inline links and reference definitions."""
    lines, fence = [], None
    for line in text.splitlines():
        marker = re.match(r'^\s*(`{3,}|~{3,})', line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            continue
        if fence is None:
            lines.append(line)
    prose = re.sub(r'`+[^`]*`+', '', '\n'.join(lines))
    inline = re.findall(r'!?\[[^\]\n]*\]\(\s*(<[^>]*>|[^\s)]+)(?:\s+[\'\"][^)]*[\'\"])?\s*\)', prose)
    references = re.findall(r'^\s*\[[^\]\n]+\]:\s*(<[^>]*>|\S+)', prose, re.MULTILINE)
    return [value.strip('<>') for value in inline + references]


def classify(repository, base_sha, head_sha):
    repository = Path(repository)
    if not all(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{40}', value)
               for value in (base_sha, head_sha)):
        raise ValueError('IMPACT_SHA_INVALID')
    for value in (base_sha, head_sha):
        if _git(repository, 'rev-parse', '--verify', value + '^{commit}').decode().strip() != value:
            raise ValueError('IMPACT_COMMIT_MISMATCH')
    if _git(repository, 'rev-parse', 'HEAD').decode().strip() != head_sha:
        raise ValueError('IMPACT_CHECKOUT_MISMATCH')
    if _git(repository, 'status', '--porcelain', '--untracked-files=all'):
        raise ValueError('IMPACT_CHECKOUT_DIRTY')
    require_release_tree(repository, head_sha)
    # --no-renames preserves deletion of a non-Markdown source even if the
    # same bytes reappear with a .md suffix. Compare exact trees, not merge-base.
    changed = sorted(set(_git(repository, 'diff', '--name-only', '--no-renames', '-z',
                              base_sha, head_sha, '--').decode().rstrip('\0').split('\0')))
    if changed == ['']:
        raise ValueError('IMPACT_EMPTY_DIFF')
    docs_only = all(PurePosixPath(path).suffix.lower() == '.md' for path in changed)
    report = {'schema': 'porota.predeploy.impact.v1', 'base_sha': base_sha, 'head_sha': head_sha,
              'head_tree': _git(repository, 'rev-parse', head_sha + '^{tree}').decode().strip(),
              'classification': 'DOCUMENTATION_ONLY' if docs_only else 'APPLICATION_RELEASE',
              'changed_paths': changed, 'documentation_validated': False, 'local_links_checked': 0}
    if docs_only:
        entries = {}
        for item in _git(repository, 'ls-tree', '-r', '-t', '-z', head_sha).split(b'\0'):
            if item:
                metadata, path = item.split(b'\t', 1)
                mode, kind, blob = metadata.decode().split()
                entries[path.decode()] = (mode, kind, blob)
        for path in changed:
            if path not in entries:  # An explicitly removed document has no head blob.
                continue
            mode, kind, blob = entries[path]
            if mode not in {'100644', '100755'} or kind != 'blob':
                raise ValueError('DOCUMENT_NOT_REGULAR')
            text = _git(repository, 'cat-file', 'blob', blob).decode('utf-8')
            if '\0' in text or re.search(r'^(?:<{7}|>{7})(?:\s|$)', text, re.MULTILINE):
                raise ValueError('DOCUMENT_CONFLICT_OR_INVALID_TEXT')
            for link in _document_links(text):
                target = urlsplit(link)
                if target.scheme or target.netloc or not target.path:
                    continue
                decoded = unquote(target.path)
                local = posixpath.normpath(decoded.lstrip('/') if decoded.startswith('/') else
                                          posixpath.join(posixpath.dirname(path), decoded))
                if local == '..' or local.startswith('../') or (local != '.' and local not in entries):
                    raise ValueError('DOCUMENT_LINK_MISSING:' + path + ':' + link)
                report['local_links_checked'] += 1
        report['documentation_validated'] = True
    return report


# Early-failure prioritization only; a domain label is not proof of independence.
# Shared trading/risk/ledger/provider code, dependency changes, policies,
# tests (including fixtures), unknown paths and deletions take the full path first.
_FOCAL_DOMAINS = {
    "FCI": (("rc6_fund_paper_", "rc6_fund_treasury.py"), ("fund", "fci", "risk", "ledger", "exit")),
    "SCALPING": (("cf_intraday_scalping.py", "rc6_scalping_"), ("scalping", "risk", "ledger", "exit")),
    "DASHBOARD": (("rc6_trader_dashboard/",), ("dashboard", "chromium", "paper", "ledger")),
}
# Exact, manually reviewed family module -> static consumer chain(s).
# These hints prioritize tests only; cross-family/shared risk/provider changes
# still require FULL_FIRST. Never extrapolate from a filename prefix.
_FAMILY_PRIVATE = {
    "am_us_equity_calendar_rc6.py": ("CEDEARS", (
        ("tests/test_rc6_cedear_underlying_calendar.py",),
        ("tests/test_rc6_us_equity_calendar_years.py",),
    )),
    "rc6_etf_native_paper_model.py": ("ETFS", (("tests/test_rc6_etf_native_paper_model.py",),)),
    "rc6_option_expiry_review.py": ("OPCIONES", (("tests/test_rc6_option_expiry_review.py",),)),
    "rc6_a3_book_contract.py": ("FUTUROS", (
        ("rc6_futures_visor.py", "tests/test_rc6_visor_futures.py"),
    )),
    "rc6_caucion_fee_model.py": ("CAUCIONES", (("tests/test_rc6_a150_caucion_public_model.py",),)),
    "rc6_fund_paper_strategy.py": ("FCI", (("tests/test_rc6_fund_paper_strategy.py",),)),
}
_FAMILY_IMPORT_MODULES = {
    "am_us_equity_calendar_rc6.py": {"__future__", "datetime", "types", "zoneinfo"},
    "rc6_etf_native_paper_model.py": {"__future__", "decimal", "hashlib", "json",
                                     "bs_instrument_contracts", "rc6_performance.costs"},
    "rc6_option_expiry_review.py": {"__future__", "dataclasses", "datetime", "decimal",
                                     "hashlib", "json", "re", "typing", "zoneinfo",
                                     "bs_instrument_contracts"},
    "rc6_a3_book_contract.py": {"__future__", "decimal", "re", "bs_instrument_contracts",
                                "rc6_a3_future_contract_policy"},
    "rc6_caucion_fee_model.py": {"decimal"},
    "rc6_fund_paper_strategy.py": {"__future__", "hashlib", "json", "re", "dataclasses",
                                    "decimal", "bs_instrument_contracts", "rc6_fund_paper_allocator"},
}
_FAMILY_SHARED = {
    "rc6_iol_public_equity_cost_model.py": ("ACCIONES", "CEDEARS"),
    "fe_fixed_income_nominal_contract_rc6.py": ("BONOS", "LETRAS", "OBLIGACIONES"),
    "rc6_fixed_income_terms_contract.py": ("BONOS", "LETRAS", "OBLIGACIONES"),
}


def _static_imports(repository, sha, path):
    """Parse—not import or execute—the exact tracked source object."""
    tree = ast.parse(_git(repository, "show", f"{sha}:{path}"), filename=path)
    imports = set()
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(("import", alias.name, alias.asname or ""))
                modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module:
                raise ValueError("UNVERIFIED_RELATIVE_IMPORT")
            for alias in node.names:
                if alias.name == "*":
                    raise ValueError("UNVERIFIED_STAR_IMPORT")
                imports.add(("from", node.module, alias.name, alias.asname or ""))
            modules.add(node.module)
        elif isinstance(node, ast.Call) and (
                isinstance(node.func, ast.Name) and node.func.id in
                {"__import__", "import_module", "exec", "eval", "compile"}
                or isinstance(node.func, ast.Attribute) and node.func.attr in
                {"__import__", "import_module", "exec", "eval"}):
            raise ValueError("UNVERIFIED_DYNAMIC_DEPENDENCY")
    return imports, modules


def _family_hints(repository, base_sha, head_sha, path, regular):
    """Fail closed if source imports change or a pinned consumer chain breaks."""
    family, chains = _FAMILY_PRIVATE[path]
    try:
        before, before_modules = _static_imports(repository, base_sha, path)
        after, after_modules = _static_imports(repository, head_sha, path)
        if (before != after or not before_modules <= _FAMILY_IMPORT_MODULES[path]
                or not after_modules <= _FAMILY_IMPORT_MODULES[path]):
            return None
        hints = set()
        for chain in chains:
            producer = path
            for consumer in chain:
                if consumer not in regular:
                    return None
                _, imports = _static_imports(repository, head_sha, consumer)
                module = producer.removesuffix(".py").replace("/", ".")
                if module not in imports:
                    return None
                producer = consumer
            hints.add(chain[-1])
        return family, hints
    except (ValueError, SyntaxError, UnicodeError):
        return None


_TEST_PATH = re.compile(r"tests/test_[A-Za-z0-9_]+\.py\Z")


def regression_advice(repository, base_sha, head_sha):
    """Return a conservative early focal plan from the *exact* clean Git diff.

    No tests are exempted from the release quorum. Hints are intentionally
    additive, never used for admission; unmapped/ambiguous changes go FULL_FIRST.
    """
    report = classify(repository, base_sha, head_sha)
    result = {"schema": "porota.regression.advice.v1", "base_sha": base_sha,
              "head_sha": head_sha, "head_tree": report["head_tree"],
              "mode": "FULL_FIRST", "domains": [], "focal_test_paths": [],
              "full_release_quorum_required": True, "automatic_go": False}
    if report["classification"] == "DOCUMENTATION_ONLY":
        result["mode"] = "DOCUMENTATION_ONLY"
        # The existing documentation contract still decides release behavior.
        return result
    changed = report["changed_paths"]
    structural = _git(repository, "diff", "--name-only", "--no-renames", "--diff-filter=ADT",
                      "-z", base_sha, head_sha, "--")
    if structural:
        return result
    entries = {}
    for item in _git(repository, "ls-tree", "-r", "-z", head_sha).split(b"\0"):
        if item:
            metadata, name = item.split(b"\t", 1)
            mode, kind, _ = metadata.decode().split()
            entries[name.decode()] = (mode, kind)
    regular = {p for p, value in entries.items() if value in {("100644", "blob"), ("100755", "blob")}}
    domains = set()
    hints = set()
    legacy_domains = set()
    # Identified multi-family scopes are informational; no focal execution
    # recommendation for shared economics or contract modules.
    if all(path in regular and path in _FAMILY_SHARED for path in changed):
        result["domains"] = sorted({family for path in changed for family in _FAMILY_SHARED[path]})
        return result
    for path in changed:
        if path not in regular:
            return result
        if path.startswith("tests/"):
            # Changed tests may alter assertions, fixtures, or test collection.
            # A domain-like filename is not evidence of an isolated edit.
            return result
        if path in _FAMILY_PRIVATE:
            qualified = _family_hints(repository, base_sha, head_sha, path, regular)
            if qualified is None:
                return result
            family, tests = qualified
            domains.add(family)
            hints.update(tests)
            continue
        # FCI retains only exact, reviewed family paths above. Other
        # historical FCI runtime/allocator/ledger files are full-first.
        matched = {domain for domain, (prefixes, _) in _FOCAL_DOMAINS.items()
                   if domain != "FCI"
                   if any(path == prefix if prefix.endswith(".py") else path.startswith(prefix)
                          for prefix in prefixes)}
        if len(matched) != 1:
            return result  # Includes governance/docs mixed with source, dependencies and shared code.
        domains.update(matched)
        legacy_domains.update(matched)
    tests = {p for p in regular if _TEST_PATH.fullmatch(p)}
    hinted = set(hints)
    for domain in legacy_domains:
        words = _FOCAL_DOMAINS[domain][1]
        relevant = {p for p in tests if any(word in PurePosixPath(p).name for word in words)}
        if not relevant:
            return result
        hinted.update(relevant)
    if not hinted:
        return result
    result.update(mode="FOCAL_FIRST", domains=sorted(domains), focal_test_paths=sorted(hinted))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', type=Path, default=Path.cwd())
    parser.add_argument('--base-sha', required=True)
    parser.add_argument('--head-sha', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--github-output', type=Path)
    parser.add_argument('--regression-advice', action='store_true', help='Non-authorizing early focal test hints; never a release classification')
    arguments = parser.parse_args()
    if arguments.regression_advice and arguments.github_output:
        parser.error("regression advice cannot write release outputs")
    report = (regression_advice if arguments.regression_advice else classify)(
        arguments.repository, arguments.base_sha, arguments.head_sha)
    arguments.output.write_text(json.dumps(report, sort_keys=True) + '\n')
    if arguments.github_output:
        with arguments.github_output.open('a') as output:
            for field in ('base_sha', 'head_sha', 'head_tree', 'classification', 'documentation_validated'):
                value = str(report[field]).lower() if isinstance(report[field], bool) else report[field]
                output.write(field + '=' + value + '\n')
    print(json.dumps(report, sort_keys=True))


if __name__ == '__main__':
    main()
