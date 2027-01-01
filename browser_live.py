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
    # Twelve quarters, and one without a reported amount is marked as missing instead of drawn as zero.
    assert page.locator(".quarters .bar, .quarters .none").count() == 12
    assert page.locator(".quarters .none").count() == page.locator('.quarters button[aria-label*="no amount reported"]').count() > 0
    # Program funding stays apart from calendar-year totals, and a capture gap is stated next to the number.
    page.locator(".funding tbody tr").first.wait_for()
    assert "does not say which contract action" in page.locator(".funding").inner_text()
    # Each recipient is checked against the source's own total. Unreviewed family members are counted, not named.
    who = page.locator(".recipients")
    who.get_by_role("table", name="Recipient totals").locator("tbody tr").first.wait_for()
    assert "can change from year to year" in who.inner_text()
    # A law appears only with a reviewed link, and money without one stays visible.
    page.locator(".laws .pair").first.wait_for()
    assert "does not show why an award was made" in page.locator(".laws").inner_text()
    assert "Obligations reported in FY 2025" in page.locator(".funding").inner_text()
    # Every award left out is counted with its reason, and without an amount.
    # The demo's newest reading of one award and one yearly total was refused. Both stay, marked as an earlier reading.
    refused = page.get_by_role("table", name="Refreshes not accepted")
    refused.locator("tbody tr").nth(1).wait_for()
    assert refused.locator("tbody tr").count() == 2 and "$" not in refused.inner_text() and "Reading of 20" in refused.inner_text()
    assert "1 award is shown from an earlier reading" in page.locator(".funding .not-refreshed").inner_text()
    assert "was refused" in who.locator(".not-refreshed").inner_text()
    if SHOTS:
        page.locator(".refreshes").screenshot(path=f"{SHOTS}/refreshes.png")
    page.locator(".rank", has_text="Juniper Delta").click()
    page.locator(".refreshes", has_text="None for this organization.").wait_for()
    page.locator(".held-awards", has_text="1 award: the stated total leaves out older rows without a fund code").wait_for()
    assert "$" not in page.locator(".held-awards").inner_text()
    page.locator(".rank", has_text="Meridian Vale").click()
    page.get_by_text("Full coverage").wait_for()
    page.locator(".rank", has_text="Arcwell Union").click()
    page.get_by_text("Complete award listings cover 273 of 365 days.").wait_for()
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/overview.png", full_page=True)
    page.locator(".rank", has_text="Meridian Vale").click()
    page.get_by_label("Calendar year").select_option("2024")
    page.locator(".laws tbody tr", has_text="Simulated Appropriations Act").wait_for()
    who.get_by_text("Matches the source total").wait_for()
    assert "Awaiting a decision, not counted · 1" in who.inner_text() and "INSTRUMENTS" not in who.inner_text().upper()
    assert who.get_by_text("Withheld", exact=True).count() == 2
    assert "does not establish ownership" in who.inner_text()
    if SHOTS:
        who.screenshot(path=f"{SHOTS}/recipients.png")
    # Enacted amounts are shown for the whole account and never attributed to an award.
    page.locator(".laws tbody tr", has_text="118 STAT. 9001").wait_for()
    assert "none of this money is attributed to an award" in page.locator(".laws").inner_text()
    if SHOTS:
        page.locator(".laws").screenshot(path=f"{SHOTS}/appropriations.png")
    # Every cited bill is counted, and the chain states what it cannot show.
    chains = page.locator(".chains")
    assert chains.get_by_label("Bill citations").input_value() == "stated"
    chains.get_by_text("No enacted law is cited on this basis.").wait_for()
    chains.get_by_label("Bill citations").select_option("all")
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
    assert "CRS lists this bill as contained in the law" in related.inner_text() and "$" not in related.inner_text()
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
    # Keep the server's closing balance unchanged and corrupt a single observation.
    toggle = chains.get_by_role("button", name="2024 Q2, show lines")
    def altered(route):
        response = route.fetch()
        data = response.json()
        data["lines"][0]["obligation"] = "225000000.01"
        route.fulfill(response=response, json=data)
    toggle.press("Enter")
    page.route("**/lines?*", altered)
    toggle.press("Enter")
    chains.get_by_text("These funding lines do not reconcile.", exact=False).wait_for()
    assert not chains.get_by_text("The running total matches the quarter.").count()
    page.unroute("**/lines?*")

    # Legacy records can prove the net but not the underlying split.
    def legacy(route):
        response = route.fetch()
        data = response.json()
        for key in ("total", "counted"):
            data[key].update(source_rows=None, increases=None, decreases=None)
        for row in data["lines"]:
            row.update(source_rows=None, source_reductions=None)
        route.fulfill(response=response, json=data)
    toggle.press("Enter")
    page.route("**/lines?*", legacy)
    toggle.press("Enter")
    chains.get_by_text("Gross increases and reductions unavailable", exact=False).wait_for()
    assert "Net $225,000,000.00" in chains.locator(".lines").inner_text()
    page.unroute("**/lines?*")
    # Validate signed running totals independently across a page boundary and back.
    def split_page(route):
        from urllib.parse import parse_qs, urlsplit
        start = int(parse_qs(urlsplit(route.request.url).query)["offset"][0])
        response = route.fetch(url=route.request.url.replace("offset=25", "offset=0"))
        data = response.json()
        data["offset"] = start
        line = data["lines"][0]
        data["lines"] = [dict(line, position=i+1, obligation="9000001.00" if i<25 else "-25.00",
                              running=f"{(i+1)*9000001}.00" if i<25 else "225000000.00",
                              source_rows=1, source_reductions="0.00" if i<25 else "-25.00")
                         for i in range(start, min(start+25,26))]
        for key in ("total", "counted"):
            data[key].update(lines=26, source_rows=26, increases="225000025.00", decreases="-25.00")
        route.fulfill(response=response, json=data)
    toggle.press("Enter")
    page.route("**/lines?*", split_page)
    toggle.press("Enter")
    chains.get_by_role("button", name="Next", exact=True).press("Enter")
    chains.get_by_text("The running total matches the quarter.").wait_for()
    assert "Lines 26 to 26" in chains.locator(".lines").inner_text()
    chains.get_by_role("button", name="Previous", exact=True).press("Enter")
    chains.get_by_text("Lines 1 to 25", exact=False).wait_for()
    page.unroute("**/lines?*")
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
