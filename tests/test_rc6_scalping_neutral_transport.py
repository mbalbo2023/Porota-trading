"""The active IOL scalping consumer must not import the retired transport."""
import ast
from pathlib import Path


def test_native_scalping_transport_is_provider_neutral():
    source = Path(__file__).resolve().parents[1] / "cf_intraday_scalping.py"
    functions = {
        node.name: node
        for node in ast.parse(source.read_text(encoding="utf-8")).body
        if isinstance(node, ast.FunctionDef)
    }
    # Both active entry points must catch the exact neutral gateway exception;
    # the isolated legacy worker elsewhere remains archival test compatibility.
    for name in ("_run_iol_scalping", "_merge_iol_stream_windows"):
        imports = [node for node in ast.walk(functions[name])
                   if isinstance(node, (ast.ImportFrom, ast.Import))]
        assert any(isinstance(node, ast.ImportFrom)
                   and node.module == "rc6_readonly_unix_transport"
                   and any(alias.name == "SharedFeedUnavailable" for alias in node.names)
                   for node in imports), name
        modules = {module for node in imports for module in
                   ([node.module or ""] if isinstance(node, ast.ImportFrom)
                    else [alias.name for alias in node.names])}
        assert not any(module.startswith(("rc6_ppi_", "bd_ppi_", "c_ppi_"))
                       for module in modules), (name, modules)
