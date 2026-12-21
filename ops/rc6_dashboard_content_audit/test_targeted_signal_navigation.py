"""Local browser: submenu absent on home; target must click two real menus."""
from html import escape
from pathlib import Path
import shutil
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from scripts import rc6_dashboard_playwright_postdeploy as release
from semantic_visual_audit import navigate_signal_menu


BASE="http://porota-local.invalid"


def document(path):
    view=release.CANONICAL_PATHS[path]
    primary=next(r for r in release.PRIMARY_ROUTES if release.CANONICAL_PATHS[r][0]==view[0])
    def link(r,active):
        selected=" aria-current='page'" if active else ""
        return f"<a href='{escape(r)}'{selected}>{escape(release.NAVIGATION_LABELS[r])}</a>"
    main="".join(link(r,r==primary) for r in release.PRIMARY_ROUTES)
    # Real navigation contract: current destination's submenu only.
    sub="".join(link(r,r==path) for r in release.SUBROUTES[view[0]])
    return ("<!doctype html><html><head><meta charset='utf-8'></head><body>"
            "<div id='porota-paper-mode' aria-label='MODO SIMULACIÓN PRODUCTIVA'></div>"
            f"<nav id='porota-canonical-nav'>{main}</nav><nav class='subnav'>{sub}</nav>"
            "<header id='terminal-header'></header>"
            f"<main id='terminal-content' data-view='{'/'.join(view)}'>Fixture</main></body></html>").encode('ascii','xmlcharrefreplace').decode('ascii')


def test_targeted_signals_requires_primary_and_subplot_clicks():
    binary=shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    assert binary is not None
    requested=[]
    with sync_playwright() as api, api.chromium.launch(executable_path=binary, args=["--no-sandbox"]) as browser:
        page=browser.new_page()
        def route(r):
            path=urlsplit(r.request.url).path
            if path not in release.CANONICAL_PATHS:
                r.abort()
                return
            if r.request.is_navigation_request():
                requested.append(path)
            r.fulfill(status=200,headers={"content-type":"text/html; charset=utf-8","x-porota-projection":release.PROJECTION_SCHEMA},
                      body=document(path))
        page.route("**/*",route)
        page.goto(BASE+"/")
        assert page.locator("#porota-paper-mode").get_attribute("aria-label") == "MODO SIMULACIÓN PRODUCTIVA"
        assert page.locator("#porota-canonical-nav").get_by_role("link", name="Analítica", exact=True).count()==1
        assert page.locator(".subnav a[href='/analitica/senales']").count()==0
        # Reproduce the exact old runner: it can load the document via direct
        # fallback, but does NOT prove actual menu navigation.
        old={}
        release.audit_route(page,BASE,"/analitica/senales",release.CANONICAL_PATHS["/analitica/senales"],old)
        assert old["verified"] and not old["menu_click_verified"] and old["navigation"]=="DIRECT_FALLBACK", old
        page.goto(BASE+"/")
        requested.clear()
        row={}
        nav=navigate_signal_menu(page,BASE,release,row)
        assert row["via_parent_menu"] and row["parent_navigation"]=="PRIMARY_MENU", row
        assert nav["verified"] and nav["menu_click_verified"] and nav["navigation"]=="SUBMENU", nav
        assert requested==["/analitica","/analitica/senales"]
        assert page.url==BASE+"/analitica/senales"


def test_route_contract_no_direct_fallback_accepted():
    from types import SimpleNamespace
    import pytest
    calls=[]
    class FakeRelease:
        CANONICAL_PATHS=release.CANONICAL_PATHS
        def audit_route(self,page,base,target,view,row):
            calls.append(target)
            proper=(target=="/analitica" and page.url==base+"/") or (
                target=="/analitica/senales" and page.url==base+"/analitica")
            row.update(verified=True,menu_click_verified=proper,
                       navigation=("PRIMARY_MENU" if target=="/analitica" else "SUBMENU") if proper else "DIRECT_FALLBACK")
            page.url=base+target
    page=SimpleNamespace(url=BASE+"/")
    row={}
    result=navigate_signal_menu(page,BASE,FakeRelease(),row)
    assert calls==["/analitica","/analitica/senales"] and row["parent_menu_verified"] and result["menu_click_verified"]
    calls.clear()
    # Simulate a bad precondition that leads the primary helper to direct fallback.
    page.url=BASE+"/en-vivo"
    with pytest.raises(ValueError,match="ANALYTICS_PARENT_MENU_UNVERIFIED"):
        navigate_signal_menu(page,BASE,FakeRelease(),{})
    assert calls==["/analitica"]

