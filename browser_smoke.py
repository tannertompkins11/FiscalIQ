import os
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
    page=browser.new_page(viewport={"width":1440,"height":1020})
    external=[]
    page.on("request", lambda r: external.append(r.url) if r.url.startswith("http") else None)
    page.context.set_offline(True)
    page.goto(Path(os.environ.get("FISCALIQ_PREVIEW","index.html")).resolve().as_uri())
    page.wait_for_selector(".rank")
    assert page.locator('.rank').count()==8
    page.get_by_label("Sector").select_option("Healthcare")
    assert page.locator('.rank').count()==2
    page.get_by_label("Calendar year").select_option("2023")
    page.get_by_role("button",name="Lobbying expenses",exact=False).press("Enter")
    page.locator(".rank").last.press("Enter")
    page.locator(".cta").press("Enter")
    page.locator(".node", has_text="SIM BILL 2023-6").wait_for()
    page.locator(".example > details > summary").press("Enter")
    page.locator(".quarter-data summary").press("Enter")
    table = page.get_by_role("table", name="Calendar quarter evidence")
    assert table.locator("tbody tr").count() == 8
    assert "$315,000,000.00" in table.inner_text() and "No reviewed link" in table.inner_text()
    assert page.locator(".example .timeline .bar").count() == 5
    # The stored lines behind one quarter work offline and from the keyboard.
    page.locator(".example").get_by_role("button", name="$315,000,000.00, 2024 Q1, show lines").press("Enter")
    page.get_by_text("The running total matches the quarter.").wait_for()
    assert "CONT_AWD_SIM_1_2024" in page.get_by_role("table", name="2024 Q1 funding lines").inner_text()
    page.locator(".example").get_by_role("button", name="1 line, 2023 Q1, show lines").press("Enter")
    page.get_by_role("table", name="2023 Q1 funding lines").get_by_text("Reported before the law or account began").wait_for()
    if len(sys.argv) > 1:
        page.locator(".example").screenshot(path=f"{sys.argv[1]}/offline.png")
    page.set_viewport_size({"width":375,"height":812})
    for i in range(2):
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
        page.locator(".cta").press("Enter")
    assert not external, external
    browser.close()
print("Browser smoke passed")
