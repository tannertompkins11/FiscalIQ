import os
from pathlib import Path
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
    page=browser.new_page(viewport={"width":1440,"height":1020})
    page.goto(Path("index.html").resolve().as_uri())
    page.wait_for_selector(".rank")
    assert page.locator('.rank').count()==8
    page.get_by_label("Sector").select_option("Healthcare")
    assert page.locator('.rank').count()==2
    page.get_by_label("Calendar year").select_option("2023")
    page.get_by_role("button",name="Lobbying expenses",exact=False).press("Enter")
    page.locator(".rank").last.press("Enter")
    page.locator(".cta").press("Enter")
    page.get_by_text("SIM BILL 2023-6").first.wait_for()
    page.locator(".example > details > summary").press("Enter")
    page.locator(".quarter-data summary").press("Enter")
    table = page.get_by_role("table", name="Calendar quarter evidence")
    assert table.locator("tbody tr").count() == 7
    assert "$315,000,000.00" in table.inner_text() and "No reviewed link" in table.inner_text()
    assert page.locator(".example .timeline .bar").count() == 5
    page.set_viewport_size({"width":375,"height":812})
    for i in range(2):
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
        page.locator(".cta").press("Enter")
    browser.close()
print("Browser smoke passed")
