"""Shared exact test source-span identity; no CI, policy or execution authority."""
import ast
import hashlib


class SelectorIdentityError(ValueError):
    pass


def _require(ok, reason):
    if not ok:
        raise SelectorIdentityError(reason)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def selectors(path, data):
    """Exact declared test identities and source spans, independent of AST ABI.

    Python 3.12 adds empty type_params to FunctionDef/ClassDef; hashing
    ast.dump() made the very same source compare differently on 3.11.
    Hash complete original source lines (including decorators), not the
    interpreter-specific AST serialization. Parse the control grammar.
    """
    try:
        tree = ast.parse(data, filename=path, feature_version=(3, 11))
    except (SyntaxError, ValueError, TypeError):
        raise SelectorIdentityError("DUAL_SUITE_TEST_DEFINITION_UNVERIFIED") from None
    names = {}
    lines = data.splitlines(keepends=True)
    def visit(nodes, prefix):
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                visit(node.body, prefix + node.name + "::")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                key = path + "::" + prefix + node.name
                _require(key not in names, "DUAL_SUITE_DUPLICATE_TEST_DEFINITION")
                first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                last = node.end_lineno
                _require(isinstance(first, int) and isinstance(last, int)
                         and 1 <= first <= last <= len(lines),
                         "DUAL_SUITE_TEST_SPAN_UNVERIFIED")
                names[key] = _digest(b"".join(lines[first - 1:last]))
    visit(tree.body, "")
    return names
