"""Source-CI regression for real Chromium's page/context ownership (#1723).

This protocol double models the documented one-page convenience context. It
exercises the actual run_exact orchestration, not an installed browser or UI.
The existing mandatory real Chromium gate remains the behavioral authority.
"""
from contextlib import contextmanager, nullcontext
from types import ModuleType, SimpleNamespace
import json
import sys

from tests import ci_trader_terminal_browser as gate


class Context:
    def __init__(self, *, owned=False):
        self.owned = owned
        self.closed = False
        self.pages = []

    def new_page(self):
        if self.owned and self.pages:
            raise RuntimeError("Please use browser.new_context()")
        assert not self.closed
        page = SimpleNamespace(context=self)
        self.pages.append(page)
        return page

    def close(self):
        self.closed = True


class Browser:
    def __init__(self):
        self.contexts = []

    def new_page(self, **_options):
        context = Context(owned=True)
        self.contexts.append(context)
        return context.new_page()

    def new_context(self, **_options):
        context = Context()
        self.contexts.append(context)
        return context


def test_exact_browser_contexts_are_owned_and_retirement_checked_once(tmp_path, monkeypatch):
    browser = Browser()
    playwright = ModuleType("playwright")
    sync_api = ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: nullcontext(SimpleNamespace(
        chromium=SimpleNamespace(launch=lambda **_: nullcontext(browser))))
    monkeypatch.setitem(sys.modules, "playwright", playwright)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)
    captures = {"checks": [], "retirement": 0}

    @contextmanager
    def fixture(directory):
        yield tmp_path / "fixture.db", None

    @contextmanager
    def server(database, *, slow_navigation, safety_script_sent):
        assert slow_navigation
        captures["safety"] = safety_script_sent
        yield "http://127.0.0.1:12345"

    def case(page, *_args):
        captures["checks"].append(page.context)
        return {}

    def retirement(page, _origin):
        # Same nested-page API used by the existing canonical route auditor.
        page.context.new_page()
        captures["retirement"] += 1
        return dict(gate.visual.RETIRED_PRESENTATION)

    def navigate(origin, receipt, *, channel):
        # Model the canonical auditor's explicitly owned context.
        context = Context()
        receipt["paper_only_navigation"] = gate.visual.audit_paper_only_navigation(context.new_page(), origin)
        context.close()
        receipt["paper_safety_navigation"] = {"get_status": 200, "stage": "VIEW"}
        captures["safety"].set()

    monkeypatch.setattr(gate, "release_fixture", fixture)
    monkeypatch.setattr(gate, "serve_fixture", server)
    for name in ("require_independent_detail_inventory", "require_daily_volume", "require_strategy_reason_wrap", "require_journal_session"):
        monkeypatch.setattr(gate, name, case)
    monkeypatch.setattr(gate.visual, "audit_paper_only_navigation", retirement)
    monkeypatch.setattr(gate.visual, "navigate", navigate)
    def coverage(receipt):
        assert receipt["paper_only_navigation"] == gate.visual.RETIRED_PRESENTATION

    monkeypatch.setattr(gate.visual, "require_full_coverage", coverage)
    gate.run_exact(tmp_path, "chrome")
    assert len(captures["checks"]) == len(browser.contexts) == 4
    assert len({id(context) for context in captures["checks"]}) == 4
    assert all(not context.owned and context.closed for context in browser.contexts)
    assert captures["retirement"] == 1
    receipt = json.loads((tmp_path / "browser-gate.json").read_text())
    assert receipt["paper_only_navigation"] == gate.visual.RETIRED_PRESENTATION
    assert receipt["state"] == "ARTEFACTO_VALIDADO"


def test_fixture_page_closes_context_even_if_a_case_fails():
    import pytest

    browser = Browser()
    with pytest.raises(ValueError, match="synthetic scenario failure"):
        with gate.fixture_page(browser) as page:
            # An explicit context permits a child tab, like the real auditor.
            page.context.new_page()
            raise ValueError("synthetic scenario failure")
    assert len(browser.contexts) == 1 and browser.contexts[0].closed
