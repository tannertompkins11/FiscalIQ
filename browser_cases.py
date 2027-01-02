"""Browser check of doubtful matches, source pages and the investigation workspace. Start `python -m fiscaliq serve` on synthetic data first."""
import csv
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8000/"
SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
with sync_playwright() as p, tempfile.TemporaryDirectory() as folder:
    browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
    context = browser.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True, device_scale_factor=2 if SHOTS else 1)
    context.set_default_timeout(15000)
    page = context.new_page()
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))

    def shot(target, name):
        if SHOTS:
            target.screenshot(path=f"{SHOTS}/{name}.png")

    def saved():
        return page.get_by_role("table", name="Saved evidence")

    def fetch(button):
        with page.expect_download() as info:
            page.get_by_role("button", name=button).click()
        path = Path(folder) / info.value.suggested_filename
        info.value.save_as(path)
        return path

    page.goto(URL)
    page.locator(".rank", has_text="Meridian Vale").click()
    chains = page.locator(".chains")
    laws = chains.get_by_role("table", name="Enacted laws whose bills are cited")
    chains.locator("section.doubtful").wait_for()
    assert chains.get_by_label("Bill citations").input_value() == "stated" and laws.count() == 0
    chains.get_by_label("Bill citations").select_option("supported")
    laws.locator("tbody tr").first.wait_for()
    # Doubtful matches are apart by default, with the reason and without money.
    assert "119-9901" not in laws.inner_text() and "Assumed" in laws.inner_text()
    doubtful = chains.locator("section.doubtful")
    assert "119-9901" in doubtful.inner_text() and "not confirmed relationships" in doubtful.inner_text() and "$" not in doubtful.inner_text()
    doubtful.get_by_role("button", name="Show records").press("Enter")
    doubtful.get_by_text("Could also mean 118-s-99001").first.wait_for()
    shot(chains, "doubtful")
    chains.get_by_label("Bill citations").select_option("all")
    laws.get_by_text("Includes doubtful").wait_for()
    assert chains.locator("section.doubtful").count() == 0
    chains.get_by_label("Bill citations").select_option("supported")

    # A line opens to the exact responses behind it. A line without recorded reversals says so.
    laws.locator("tr", has_text="118-9901").get_by_role("button").press("Enter")
    chains.locator(".quarter-data summary").first.press("Enter")
    chains.get_by_role("button", name="2024 Q1, show lines").press("Enter")
    lines = page.get_by_role("table", name="2024 Q1 funding lines")
    lines.locator(".pages summary").first.press("Enter")
    assert '"award_id":"CONT_AWD_SIM_1_2024"' in lines.inner_text() and '"page":1' in lines.inner_text() and "SHA-256" in lines.inner_text()
    shot(chains.locator(".lines"), "source-pages")
    chains.get_by_role("button", name="2024 Q1, show lines").press("Enter")

    def forget(route):
        body = route.fetch().json()
        for line in body["lines"]:
            line.update(source_rows=None, source_reductions=None, source_increases=None, reversals_known=False, pages=[])
        for total in (body["total"], body["counted"]):
            total.update(source_rows=None, increases=None, decreases=None, unrecorded_lines=total["lines"], recorded=None)
        route.fulfill(json=body)
    page.route("**/lines?*", forget)
    chains.get_by_role("button", name="2024 Q2, show lines").press("Enter")
    old = chains.locator(".lines")
    old.get_by_text("Gross increases and reductions unavailable").wait_for()
    assert "Reversals not recorded" in old.inner_text() and "Source pages not kept" in old.inner_text() and "$0.00" not in old.inner_text()
    page.unroute("**/lines?*")
    chains.get_by_role("button", name="2024 Q2, show lines").press("Enter")

    # Evidence is saved from where it is read. The first save starts a case.
    chains.get_by_role("button", name="2024 Q1, show lines").press("Enter")
    lines.get_by_role("button", name=re.compile("Save line 1 to a new case")).press("Enter")
    lines.get_by_text("In case").wait_for()
    chains.get_by_role("button", name=re.compile("Save report sim-2024-q4-1")).press("Enter")
    chains.locator("tr", has_text="sim-2024-q4-1").get_by_text("In case").wait_for()  # A case lists items in the order their replies arrive.
    page.locator(".records", has_text="SOURCE RECORDS").get_by_role("button", name=re.compile("Save CONT_TX")).first.press("Enter")
    page.get_by_role("button", name="Investigations").click()
    saved().locator("tbody tr").nth(2).wait_for()
    page.get_by_text("3 unchanged, 0 changed, 0 unavailable").wait_for()

    # The time of the check is stated in UTC, whatever time zone the database answers in.
    shown = page.locator(".check-line").inner_text().split("Checked ")[1][:16]
    assert abs((datetime.now(timezone.utc) - datetime.strptime(shown, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)).total_seconds()) < 300, shown

    page.get_by_label("Case title").fill("Vale <b>review</b>")
    page.get_by_label("Question or scope").fill("Which records name P.L. 118-9901?")
    # Search with filters, then add a doubtful match on purpose.
    finder = page.get_by_role("region", name="Find evidence")
    finder.get_by_label("Kind of record").select_option("funding")
    finder.get_by_label("Largest amount").fill("-0.01")
    finder.get_by_text("3 approved records fit").wait_for()  # The reported reductions, one per year.
    finder.get_by_text("Earlier reading.", exact=False).first.wait_for()
    assert finder.get_by_role("table", name="Evidence found").inner_text().count("-$") == 3
    finder.get_by_label("Largest amount").fill("-9999999999999.99")
    finder.get_by_text("No approved record fits.").wait_for()
    finder.get_by_label("Largest amount").fill("")
    finder.get_by_label("Words or number").fill("CONT_AWD_SIM_1_2024")
    finder.get_by_text("3 approved records fit").wait_for()
    finder.get_by_label("Words or number").fill("")
    finder.get_by_label("Kind of record").select_option("citation")
    finder.get_by_text("Include doubtful bill matches (4 left out)").wait_for()
    assert "Doubtful match" not in finder.inner_text()
    finder.get_by_label("Include doubtful").check()
    found = finder.get_by_role("table", name="Evidence found")
    found.locator("tr", has_text="Doubtful match").get_by_role("button", name=re.compile("Save")).first.click()
    saved().locator("tbody tr").nth(3).wait_for()
    page.get_by_text("4 unchanged, 0 changed, 0 unavailable").wait_for()

    # Compare: shared facts are stated, unlike amounts are never subtracted.
    for box in range(3):
        saved().get_by_role("checkbox").nth(box).check()
    compare = page.get_by_role("region", name="Comparison")
    text = compare.inner_text()
    assert "Items 1 and 2 name the same public law: 118-9901." in text and "They must not be added or subtracted." in text
    assert "Order in time does not show cause." in text and "minus item" not in text
    saved().get_by_label(re.compile("^Note on")).first.fill("=Check the <script>alert(1)</script> period")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/workspace.png", full_page=True)
    page.get_by_label("Status or basis").select_option("doubtful")
    assert saved().locator("tbody tr").count() == 1
    page.get_by_label("Status or basis").select_option("")

    # Reports: same facts in three forms, checked again first, simulated data named as such.
    report = fetch("Download report (HTML)")
    assert report.name.startswith("fiscaliq-fictional-")
    body = report.read_text(encoding="utf-8")
    assert "FICTIONAL DATA" in body and "<script" not in body and "<b>review" not in body and "Doubtful matches, not confirmed" in body
    data = json.loads(fetch("Download data (JSON)").read_text(encoding="utf-8"))
    table = list(csv.DictReader(io.StringIO(fetch("Download table (CSV)").read_text(encoding="utf-8-sig"))))
    assert len(table) == len(data["items"]) == 4 and {r["dataset"] for r in table} == {"synthetic"}
    assert data["evidence_digest"] in body and re.fullmatch("[0-9a-f]{64}", data["evidence_digest"])
    for row, item in zip(table, data["items"]):
        evidence = item["evidence"]
        assert row["amount"] == (evidence["amount"] or "") and row["source_sha256"] == evidence["source"]["payload_sha256"] and evidence["source"]["payload_sha256"] in body
        for sheet in evidence["pages"]:
            assert sheet["payload_sha256"] in body and sheet["payload_sha256"] in row["source_pages"]
    assert table[0]["note"].startswith("'=Check")
    offline = context.new_page()
    offline.goto(report.as_uri())
    offline.get_by_role("heading", name="Vale <b>review</b>").wait_for()
    if SHOTS:
        offline.screenshot(path=f"{SHOTS}/report.png", full_page=True)
    offline.close()

    # A refused account list marks the law link of the item that rests on it, and not its amount.
    def unlisted(route):
        body = route.fetch().json()
        for entry in body["items"]:
            for s in entry["item"]["supports"]:
                if s["record_type"] == "fund_code_listing":
                    s["refresh"] = dict(withheld_at="2100-01-01T00:00:00Z", reason="listing_total_differs", standing="earlier_snapshot")
        route.fulfill(json=body)
    page.route("**/api/items?*", unlisted)
    page.get_by_role("button", name="Check again").click()
    saved().locator(".link-only").first.wait_for()
    assert saved().locator(".link-only").count() == 1 and "The law link may be out of date" in saved().locator(".link-only").inner_text()
    assert page.get_by_text("Includes earlier readings.").count() == 0
    saved().locator("tr", has=page.locator(".link-only")).locator("summary", has_text="All facts").press("Enter")
    assert "Enactment of the law: 118-9901" in saved().inner_text()
    shot(saved(), "supports")
    body = fetch("Download report (HTML)").read_text(encoding="utf-8")
    assert "Earlier supporting records" in body and "Earlier readings included" not in body
    rows = list(csv.DictReader(io.StringIO(fetch("Download table (CSV)").read_text(encoding="utf-8-sig"))))
    assert sorted(r["refused_supporting_records"] for r in rows) == ["", "", "", "fund_code_listing XA"]
    page.unroute("**/api/items?*")
    page.get_by_role("button", name="Check again").click()
    saved().locator(".link-only").first.wait_for(state="detached")

    # The case survives a reload, and changed or vanished evidence is noticed.
    exported = fetch("Export case file")
    page.reload()

    def altered(route):
        body = route.fetch().json()
        changed, gone = body["items"][0], body["items"][2]
        changed["item"].update(seal="f" * 64, amount="1.23")
        gone.update(available=False, item=None)
        route.fulfill(json=body)
    page.route("**/api/items?*", altered)
    page.get_by_role("button", name="Investigations").click()
    page.get_by_text("2 unchanged, 1 changed, 1 unavailable").wait_for()
    assert "$1.23" in saved().inner_text() and "Withheld" in saved().inner_text() and "CONT_AWD_SIM_1_2024" in saved().inner_text()
    body = fetch("Download report (HTML)").read_text(encoding="utf-8")
    assert "What changed since it was saved" in body and "No longer available" in body
    # Without an answer from the database no report is made.
    page.unroute("**/api/items?*")
    page.route("**/api/items?*", lambda route: route.fulfill(status=500, body="{}"))
    page.get_by_role("button", name="Download report (HTML)").click()
    page.get_by_text("No report was made.").wait_for()
    page.unroute("**/api/items?*")
    page.get_by_role("button", name="Check again").click()
    page.get_by_text("4 unchanged, 0 changed, 0 unavailable").wait_for()

    # Cases do not depend on the organization list.
    page.route("**/api/organizations?*", lambda route: route.fulfill(json=[]))
    page.get_by_label("Sector").select_option("Energy")
    page.get_by_text("No approved organizations match").wait_for()
    page.get_by_text("4 unchanged, 0 changed, 0 unavailable").wait_for()
    page.unroute("**/api/organizations?*")
    page.get_by_label("Sector").select_option(index=0)

    # A case file moves references and notes. A file of the other dataset kind is refused.
    page.get_by_label("Import case file").set_input_files(exported)
    page.get_by_text("1 case imported.").wait_for()
    assert page.locator(".workspace select").first.locator("option").count() == 2
    page.get_by_text("4 unchanged, 0 changed, 0 unavailable").wait_for()
    foreign = Path(folder) / "foreign.json"
    foreign.write_text(exported.read_text(encoding="utf-8").replace('"synthetic"', '"production"'), encoding="utf-8")
    page.get_by_label("Import case file").set_input_files(foreign)
    page.get_by_text("Cases cannot move between the two").wait_for()
    page.get_by_role("button", name="Delete case").click()
    page.get_by_role("button", name="Yes, delete this case").click()
    assert page.locator(".workspace select").first.locator("option").count() == 1
    page.set_viewport_size({"width": 375, "height": 812})
    assert page.evaluate("document.body.scrollWidth<=innerWidth")

    # The explorer hides doubtful connections until asked.
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.get_by_role("button", name="Influence Explorer").click()
    page.locator(".node").first.wait_for()
    page.locator(".explorer select").select_option(label="Meridian Vale")
    page.locator(".node.start", has_text="Meridian Vale").wait_for()
    tick = page.get_by_label("Include doubtful bill matches")
    page.get_by_text("with doubtful reports left out").wait_for()
    before = page.locator('.edge[aria-label*="lobbying reports cite"]').count()
    tick.check()
    page.get_by_text("with doubtful reports left out").wait_for(state="detached")
    page.locator(".edge").first.wait_for()
    assert page.locator('.edge[aria-label*="lobbying reports cite"]').count() > before
    tick.uncheck()
    page.get_by_text("with doubtful reports left out").wait_for()

    # Following a shared agency shows another organization's records. They are saved under their own organization.
    shared = page.evaluate("""async()=>{
      for(const o of await (await fetch('/api/organizations?year=2025')).json()){
        const g=await (await fetch(`/api/graph?type=organization&id=${o.org_id}&year=2025&depth=2`)).json()
        for(const e of g.edges.filter(e=>e.dst_type==='agency'||e.src_type==='agency')){
          const r=await (await fetch('/api/evidence?'+new URLSearchParams({src_type:e.src_type,src_id:e.src_id,dst_type:e.dst_type,dst_id:e.dst_id,kind:e.kind,year:2025}))).json()
          if(r.some(x=>x.record_type==='award_action'&&(!x.organizations.length||!x.organizations.includes(o.org_id))))return false
        }}
      return true}""")
    assert shared

    # A reply for a view that is gone is dropped.
    held = []
    page.route("**/api/graph?*", lambda route: held.append(route) if "type=organization" not in route.request.url else route.continue_())
    page.locator(".node:not(.start)").last.click()
    page.wait_for_timeout(200)
    assert held
    page.get_by_label("Calendar year").select_option("2024")
    page.locator(".node.start").wait_for()
    page.wait_for_timeout(500)
    count = page.locator(".edge").count()
    for route in held:
        route.fulfill(json=dict(nodes=[dict(type="bill", id="stale", label="Stale", depth=1)], edges=[], truncated=False, doubtful_left_out=0))
    page.wait_for_timeout(300)
    assert page.locator(".node", has_text="Stale").count() == 0 and page.locator(".edge").count() == count
    page.unroute("**/api/graph?*")

    # Unreadable cases that cannot be set aside are never written over.
    page.evaluate("localStorage.setItem('fiscaliq.cases.synthetic', '{broken')")
    page.add_init_script("if(!sessionStorage.full){const set=Storage.prototype.setItem;Storage.prototype.setItem=function(k,v){if(k.includes('damaged'))throw Error('full');set.call(this,k,v)}}")
    page.reload()
    page.get_by_role("button", name="Investigations").click()
    page.get_by_text("there is no room to set them aside").wait_for()
    page.get_by_role("button", name="New case").click()
    page.get_by_label("Case title").wait_for()
    assert page.evaluate("localStorage.getItem('fiscaliq.cases.synthetic')") == "{broken"
    page.evaluate("sessionStorage.setItem('full','no')")
    # Damaged storage is set aside and reported, not overwritten.
    page.evaluate("localStorage.setItem('fiscaliq.cases.synthetic', '{broken')")
    page.reload()
    page.get_by_role("button", name="Investigations").click()
    page.get_by_text("Saved cases could not be read.").wait_for()
    assert page.evaluate("Object.keys(localStorage).some(k=>k.includes('damaged'))")
    assert not problems, problems
    browser.close()
print("Case workspace browser check passed")
