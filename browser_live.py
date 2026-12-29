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
    # Program funding stays apart from calendar-year totals, and a capture gap is stated next to the number.
    page.locator(".funding tbody tr").first.wait_for()
    assert "does not say which contract action" in page.locator(".funding").inner_text()
    # A law appears only with a reviewed link, and money without one stays visible.
    page.locator(".laws .pair").first.wait_for()
    assert "does not show why an award was made" in page.locator(".laws").inner_text()
    assert "Obligations reported in FY 2025" in page.locator(".funding").inner_text()
    page.get_by_text("Full coverage").wait_for()
    page.locator(".rank", has_text="Arcwell Union").click()
    page.get_by_text("Complete award listings cover 273 of 365 days.").wait_for()
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/overview.png", full_page=True)
    page.locator(".rank", has_text="Meridian Vale").click()
    page.get_by_label("Calendar year").select_option("2024")
    page.locator(".laws tbody tr", has_text="Simulated Appropriations Act").wait_for()
    # Enacted amounts are shown for the whole account and never attributed to an award.
    page.locator(".laws tbody tr", has_text="118 STAT. 9001").wait_for()
    assert "none of this money is attributed to an award" in page.locator(".laws").inner_text()
    if SHOTS:
        page.locator(".laws").screenshot(path=f"{SHOTS}/appropriations.png")
    # Every cited bill is counted, and the chain states what it cannot show.
    chains = page.locator(".chains")
    chains.get_by_text("bills cited in all loaded years").wait_for()
    assert "not that lobbying led to a law or an award" in chains.inner_text() and "not enacted under that number" in chains.inner_text()
    chains.locator("tbody tr", has_text="P.L. 118-9901").get_by_role("button").press("Enter")
    chains.locator(".timeline .bar").first.wait_for()
    assert chains.locator(".timeline .enacted").count() == 1
    assert "Congress assumed from the filing year" in chains.inner_text()
    chains.locator(".quarter-data summary").press("Enter")
    table = chains.get_by_role("table", name="Calendar quarter evidence")
    assert table.locator("tbody tr").count() == 8 and "No reviewed link" in table.inner_text()
    assert chains.locator('span[title*="/synthetic/law/118-9901"]').count() >= 5
    chains.get_by_role("button", name="2024 Q2, show lines").press("Enter")
    chains.get_by_text("The running total matches the quarter.").wait_for()
    # Related bills are listed apart, and the stated-only basis removes every assumed link.
    related = chains.get_by_role("table", name="Related bills that became law")
    assert "The law contains this bill" in related.inner_text() and "$" not in related.inner_text()
    if SHOTS:
        chains.screenshot(path=f"{SHOTS}/chains.png")
    chains.get_by_label("Bill citations").select_option("stated")
    chains.get_by_text("No enacted law is cited on this basis.").wait_for()
    assert chains.locator(".timeline").count() == 0
    # Paging: a changed set of lines is refused, and the reader is told.
    chains.get_by_label("Bill citations").select_option("all")
    page.route("**/lines?*", lambda route: route.fulfill(status=409, body="{}"))
    chains.locator(".quarter-data summary").press("Enter")  # The chosen law stays open when the basis changes back.
    chains.get_by_role("button", name="2024 Q2, show lines").press("Enter")
    chains.get_by_text("These lines changed while you were reading.").wait_for()
    page.unroute("**/lines?*")
    chains.get_by_role("button", name="Start again").press("Enter")
    chains.get_by_text("The running total matches the quarter.").wait_for()
    page.locator(".cta").click()
    page.locator(".node").first.wait_for()
    count = page.locator(".node").count()
    page.locator(".node", has_text="Simulated Defense Act").press("Enter")
    page.locator(".node", has_text="EVERFIELD NORTH").first.wait_for()
    assert page.locator(".node").count() > count
    page.locator(".node", has_text="Contract award").first.press("Enter")
    page.locator(".node", has_text="Federal account").first.wait_for()
    page.locator('.edge[aria-label*="was funded by"]').first.press("Enter")
    page.get_by_text("The source does not say which contract action it funded.").first.wait_for()
    page.locator('.edge[aria-label*="reported a fund code citing"]').first.press("Enter")
    page.get_by_text("Reviewed against the law text").first.wait_for()
    sources = page.locator(".proof details").first
    sources.locator("summary").click()
    assert all(label in sources.inner_text() for label in ("Code definition", "Account listing", "Enactment"))
    assert sources.locator('span[title^="https://example.invalid/"]').count() == 3
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/funding.png", full_page=True)
    page.locator(".node", has_text="Enacted law").first.press("Enter")
    page.locator('.edge[aria-label*="appropriated money to"]').first.press("Enter")
    page.get_by_text("The law does not state the account").first.wait_for()
    page.locator(".edge.inferred").first.press("Enter")
    page.locator(".proof", has_text="The Congress is assumed").wait_for()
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
