"""Browser check of the API-backed dashboard. Start `python -m fiscaliq serve` on synthetic data first."""
import os
import sys
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8000/"
SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(URL)
    page.get_by_text("FICTIONAL DATABASE").wait_for()
    page.locator(".rank").first.wait_for()
    assert page.locator(".rank").count() == 8
    page.get_by_text("$2.02B").wait_for()  # Matches the published fixture total for 2025.
    page.locator(".records tbody tr").first.wait_for()
    page.locator(".quarters .bar").first.wait_for()
    assert page.locator(".quarters .bar").count() == 12
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/overview.png", full_page=True)
    page.get_by_label("Calendar year").select_option("2024")
    page.locator(".cta").click()
    page.locator(".node").first.wait_for()
    count = page.locator(".node").count()
    page.locator(".node", has_text="Simulated Defense Act").press("Enter")
    page.locator(".node", has_text="EVERFIELD NORTH").first.wait_for()
    assert page.locator(".node").count() > count
    page.locator(".edge.inferred").first.press("Enter")
    page.locator(".proof tbody tr").first.wait_for()
    assert "The Congress is assumed" in page.locator(".proof").inner_text()
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/explorer.png", full_page=True)
    page.set_viewport_size({"width": 375, "height": 812})
    assert page.evaluate("document.body.scrollWidth<=innerWidth")
    # An API failure is reported and never replaced with fixture numbers.
    page.route("**/api/organizations?*", lambda route: route.fulfill(status=500, body="{}"))
    page.get_by_role("button", name="Overview").click()
    page.get_by_label("Calendar year").select_option("2023")
    page.get_by_role("alert").wait_for()
    assert page.locator(".rank").count() == 0
    assert not problems, problems
    browser.close()
print("Live browser check passed")
