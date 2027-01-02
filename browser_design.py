"""Browser check of layout, readability and hard cases. Start `python -m fiscaliq serve` on synthetic data first."""
import json
import os
from pathlib import Path
import sys

from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8000/"
OFFLINE = Path("index.html").resolve().as_uri()
SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
WIDTHS = (320, 375, 390, 768, 1024, 1280, 1440, 1920)

# Every visible text against the nearest solid background behind it. Text on a hatch or chart mark is not measured.
CONTRAST = """()=>{
  const parse=c=>{const m=c.match(/[\\d.]+/g).map(Number);return {rgb:m.slice(0,3),a:m[3]??1}}
  const lum=rgb=>{const [r,g,b]=rgb.map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4});return .2126*r+.7152*g+.0722*b}
  const back=e=>{for(;e;e=e.parentElement){const c=parse(getComputedStyle(e).backgroundColor);if(c.a===1)return c.rgb}return [255,255,255]}
  const bad=[]
  const walk=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT)
  while(walk.nextNode()){
    const t=walk.currentNode,e=t.parentElement
    if(!t.data.trim()||!e.checkVisibility({visibilityProperty:true,opacityProperty:true})||e.closest('title,option,script,button:disabled'))continue
    const s=getComputedStyle(e),svg=e.closest('svg')
    const ink=parse(svg?s.fill:s.color).rgb
    let ground=back(e)
    if(svg){const box=e.closest('.node')?.querySelector('rect');if(box)ground=parse(getComputedStyle(box).fill).rgb}
    const [a,b]=[lum(ink),lum(ground)].sort((x,y)=>y-x),ratio=(a+.05)/(b+.05)
    const large=parseFloat(s.fontSize)>=24||parseFloat(s.fontSize)>=18.66&&+s.fontWeight>=700
    if(ratio<(large?3:4.5))bad.push(`${ratio.toFixed(2)} ${t.data.trim().slice(0,40)}`)
  }
  return [...new Set(bad)]}"""
# WCAG 2.2 AA asks for 24 by 24 pixels, except for links inside a sentence.
TARGETS = """()=>[...document.querySelectorAll('button,select,summary,input,textarea,a')].filter(e=>e.checkVisibility({visibilityProperty:true})&&!e.disabled&&!e.closest('footer,td,p,.entry-foot,.scroll')&&!e.matches('input[type=file],input[type=checkbox]'))
  .filter(e=>{const r=e.getBoundingClientRect();return r.height<23.5||r.width<23.5}).map(e=>`${e.tagName} ${e.className} ${e.textContent.slice(0,30)}`)"""
SPILL = """()=>document.documentElement.scrollWidth-innerWidth"""


def amounts(route, change):
    """Serve the real reply with some values replaced, so the page is tested on figures the fixture does not have."""
    data = route.fetch().json()
    route.fulfill(json=change(data))


with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
    context = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
    page = context.new_page()
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))

    def ready():
        page.locator(".ledger .rank").first.wait_for()
        page.locator(".plot").wait_for()

    def shot(name, **options):
        if SHOTS:
            page.screenshot(path=f"{SHOTS}/{name}.png", **options)

    def ledger():
        """Rows as shown: name to text of the amount, change and rank cells, and bar geometry."""
        return page.evaluate("""()=>Object.fromEntries([...document.querySelectorAll('.ledger tbody tr')].map(r=>{
          const t=r.querySelector('.track').getBoundingClientRect(),b=r.querySelector('.track .bar')?.getBoundingClientRect(),row=r.getBoundingClientRect(),x=s=>r.querySelector(s).innerText.trim()
          return [r.querySelector('.rank').innerText,{amount:x('.amount'),change:x('.delta'),percent:x('.percent'),place:x('.place'),left:b?(b.left-t.left)/t.width:null,width:b?b.width/t.width:null,inside:!b||b.top>=row.top&&b.bottom<=row.bottom}]}))""")

    # 1. No view spills sideways at any width, and 200% zoom is a page half as wide.
    page.goto(URL)
    ready()
    page.locator(".records tbody .save").first.click()
    page.locator(".records .saved").first.wait_for()
    for width in WIDTHS + (720, 640):
        page.set_viewport_size({"width": width, "height": 450 if width in (720, 640) else 844})
        for view in ("Overview", "Influence Explorer", "Investigations"):
            page.get_by_role("button", name=view).click()
            page.locator({"Overview": ".plot", "Influence Explorer": ".trail", "Investigations": ".saved-table"}[view]).first.wait_for()
            if view == "Overview":
                page.locator(".chains section").first.wait_for()
            assert page.evaluate(SPILL) <= 0, (view, width, page.evaluate(SPILL))
            if width in (390, 1440):
                assert not page.evaluate(CONTRAST), (view, width, page.evaluate(CONTRAST))
                assert not page.evaluate(TARGETS), (view, width, page.evaluate(TARGETS))
    page.set_viewport_size({"width": 1440, "height": 900})

    # 2. Values, changes and definitions share a line across the three measures. The label stays in view while scrolling.
    page.get_by_role("button", name="Overview").click()
    ready()
    for part in ("strong", ".exact", ".delta", ".means"):
        assert len({round(b["y"]) for b in (page.locator(f".strip {part}").nth(i).bounding_box() for i in range(3))}) == 1, part
    page.evaluate("scrollTo(0,2000)")
    assert page.locator(".dataset").bounding_box()["y"] >= 0 and page.locator(".dataset").inner_text() == "Fictional data"
    page.evaluate("scrollTo(0,0)")

    # 3. Partial coverage is marked where organizations are ranked, not only in the profile, and is never given a rate of change.
    page.locator(".strip .caution").wait_for()
    row = page.locator(".ledger tbody tr", has_text="Arcwell Union")
    assert "Partial coverage" in row.inner_text() and "Not comparable" in row.inner_text() and "%" not in row.locator(".percent").inner_text()
    assert all(r["inside"] for r in ledger().values()), ledger()
    assert "partial coverage, so its rank may change" in page.locator(".lead").inner_text()
    # A total that includes a partly covered organization gets no rate of change either. The other measures keep theirs.
    moves = page.locator(".strip .delta").all_inner_texts()
    assert moves[0].startswith("Not comparable with") and "%" in moves[1], moves

    assert "Shares use reported amounts only" in page.locator(".ledger").inner_text()
    assert "Share of reported total" in page.locator(".profile").inner_text()
    shot("overview")
    # Incomplete coverage must never make a row look comparable. A retry gets one fresh batch.
    requests = []
    page.on("request", lambda r: requests.append(r.url) if "/coverage" in r.url else None)
    page.route("**/api/coverage?*", lambda route: amounts(route, lambda data: data[1:]))
    page.reload()
    page.get_by_role("alert").get_by_text("Coverage is missing", exact=False).wait_for()
    assert page.locator(".ledger .rank").count() == 0
    assert not any("%" in t for t in page.locator(".strip .delta").all_inner_texts())
    page.unroute("**/api/coverage?*")
    page.get_by_role("button", name="Try again").click()
    ready()
    assert len(requests) == 2, requests
    assert not page.get_by_role("alert").count()

    # 4. Sorting keeps the rank by amount, and the direction is announced.
    page.get_by_role("button", name="Organization", exact=True).press("Enter")
    names = page.locator(".ledger .rank").all_inner_texts()
    assert names == sorted(names) and page.locator('.ledger th[aria-sort="ascending"]').inner_text().startswith("Organization")
    assert ledger()["Meridian Vale"]["place"] == "1"
    page.locator(".ledger thead button", has_text="$ millions").press("Enter")

    # 5. Exact amounts are read with the arrow keys, not only by pointing.
    plot = page.locator(".plot")
    plot.locator('button[tabindex="0"]').focus()
    page.keyboard.press("Home")
    assert "2023 Q1" in page.locator(".columns output").inner_text() and "$291,900,000" in page.locator(".columns output").inner_text()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    assert "No amount reported" in page.locator(".columns output").inner_text()

    # 6. Negative, tied, missing, zero, tiny and very large amounts, and a very long name.
    long = "Consolidated Intercontinental Infrastructure Logistics and Environmental Remediation Holdings of North America"

    def hard(data):
        new = {"meridian-vale": ("987654321098.76", "900000000000.00"), "arcwell-union": ("-5000000.00", "1000000.00"), "lattice-orchard": (None, "288000000.00"),
               "solara-ridge": ("244000000.00", None), "everfield-north": ("244000000.00", "244000000.00"), "juniper-delta": ("0.00", "10.00"), "cobalt-strand": ("0.01", "0.00")}
        for o in data:
            if o["org_id"] in new:
                o["obligations"], o["prior_obligations"] = new[o["org_id"]]
            if o["org_id"] == "solara-ridge":
                o["name"] = long
        return data
    page.route("**/api/organizations?*", lambda route: amounts(route, hard))
    page.reload()
    ready()
    seen = ledger()
    assert seen["Arcwell Union"]["amount"] == "−5.0" and seen["Arcwell Union"]["width"] < .02 and seen["Arcwell Union"]["left"] < .001, seen["Arcwell Union"]
    assert seen["Lattice Orchard"]["amount"] == "Not reported" and seen["Lattice Orchard"]["place"] == "–" and seen["Lattice Orchard"]["width"] is None
    assert seen["Juniper Delta"]["amount"] == "0.0" and seen["Cobalt Strand"]["amount"] == "<0.1"
    assert seen[long]["place"] == seen["Everfield North"]["place"] == "2=" and seen["Everfield North"]["percent"] == "0.0%"
    assert seen["Meridian Vale"]["amount"] == "987,654.3" and page.locator(".ledger .share").count() == 0
    assert "$987,654,321,098.76" in page.locator(".profile").inner_text()
    assert "1 organization has no reported amount" in page.locator(".lead").inner_text()
    shot("hard-cases")
    for width in (320, 390, 1024):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate(SPILL) <= 0, width
    page.set_viewport_size({"width": 1440, "height": 900})
    page.unroute("**/api/organizations?*")

    # 7. While a slow reply is on its way, no earlier name or amount stays on screen.
    page.reload()
    ready()
    held = []
    page.route("**/api/*?year=2024*", lambda route: held.append(route))
    page.get_by_label("Calendar year").select_option("2024")
    page.locator(".ledger.loading").wait_for()
    text = page.locator("main").inner_text()
    assert "Meridian Vale" not in text and "$2.02B" not in text and "483" not in text and "2024" in page.locator("h1").inner_text(), text[:400]
    page.route("**/api/*?year=2024*", lambda route: route.continue_())  # Only the replies already waiting were held.
    for route in held:
        route.continue_()
    ready()
    page.unroute("**/api/*?year=2024*")
    assert "$450,000,000" in page.locator(".profile").inner_text()

    # 8. After a failure the reader can try again without reloading, and nothing is shown in place of the figures.
    page.route("**/api/organizations?*", lambda route: route.fulfill(status=503, body="{}"))
    page.get_by_label("Calendar year").select_option("2023")
    page.get_by_role("alert").wait_for()
    assert page.locator(".ledger").count() == 0
    page.unroute("**/api/organizations?*")
    page.get_by_role("button", name="Try again").press("Enter")
    ready()
    assert page.get_by_role("alert").count() == 0 and "No earlier year loaded" in page.locator(".strip").inner_text()

    # 9. The whole path by keyboard: filter, measure, organization, Explorer, source, case, report and back.
    page.get_by_label("Calendar year").select_option("2025")
    page.get_by_label("Sector").select_option("Healthcare")
    ready()
    page.get_by_role("button", name="Affiliated PAC giving").press("Enter")
    page.locator(".rank", has_text="Juniper Delta").press("Enter")
    page.locator(".cta").press("Enter")
    page.locator(".node.start", has_text="Juniper Delta").wait_for()
    page.locator('.edge[aria-label*="contributed to"]').first.press("Enter")
    page.locator(".entries li").first.wait_for()
    claim = page.locator(".proof h2").inner_text()
    assert "What this does not show" in page.locator(".proof").inner_text() and "retrieved" in page.locator(".proof").inner_text()
    page.locator(".proof .save").first.press("Enter")
    page.locator(".proof .saved").first.wait_for()
    page.get_by_role("button", name="Investigations").press("Enter")
    page.get_by_text("2 unchanged, 0 changed, 0 unavailable").wait_for()
    with page.expect_download() as info:
        page.get_by_role("button", name="Download report (HTML)").press("Enter")
    report = Path(info.value.path()).read_text(encoding="utf-8")
    assert "Evidence dated" in report and "FICTIONAL DATA" in report and "<script" not in report
    page.go_back()  # Back returns to the same trail with the same claim open.
    page.locator(".proof h2").wait_for()
    assert page.locator(".proof h2").inner_text() == claim
    page.go_back()
    ready()
    assert page.get_by_label("Sector").input_value() == "Healthcare" and "Juniper Delta" in page.locator(".profile h2").inner_text()
    assert page.locator('.strip [aria-pressed="true"]').inner_text().startswith("Affiliated PAC giving")
    page.reload()
    ready()
    assert "Juniper Delta" in page.locator(".profile h2").inner_text()  # The address holds the selection.

    # 10. The trails never join on their own, each says where it stops, and the list says the same as the map.
    page.goto(URL + "#view=explorer&org=meridian-vale&year=2025")
    page.locator(".edge").first.wait_for()
    assert page.locator(".lane .stop-title").count() == 3
    lines = page.locator(".edge").count()
    crossing = page.evaluate("""()=>{const boxes=[...document.querySelectorAll('.node rect')].map(r=>r.getBoundingClientRect())
      return [...document.querySelectorAll('.edge text,.stop text')].filter(t=>{const a=t.getBoundingClientRect();return boxes.some(b=>a.left<b.right-1&&a.right>b.left+1&&a.top<b.bottom-1&&a.bottom>b.top+1)}).map(t=>t.textContent)}""")
    assert not crossing, crossing
    page.get_by_role("button", name="List", exact=True).press("Enter")
    assert page.locator(".step").count() == lines and page.locator(".stops").count() == 3
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    page.locator(".step").first.wait_for()  # A small screen starts with the list.
    page.locator(".step-link", has_text="contributed to").first.press("Enter")
    page.get_by_role("button", name="Back to the trail").wait_for()

    # 11. Offline: same design, no network, and nothing fictional is called a source record.
    page.set_viewport_size({"width": 1440, "height": 900})
    context.set_offline(True)
    for width in WIDTHS + (720,):
        page.set_viewport_size({"width": width, "height": 844})
        for view in ("overview", "explorer"):
            page.goto(f"{OFFLINE}#view={view}&org=Meridian+Vale")
            page.reload()
            page.locator(".ledger, .trail").first.wait_for()
            assert page.evaluate(SPILL) <= 0, (view, width)
            if width in (390, 1440):
                assert not page.evaluate(CONTRAST), page.evaluate(CONTRAST)
                assert not page.evaluate(TARGETS), page.evaluate(TARGETS)
            assert "source record" not in page.locator("main").inner_text().lower()
    page.set_viewport_size({"width": 1440, "height": 900})
    page.get_by_role("button", name="List", exact=True).click()
    lobbying = page.get_by_role("region", name="Lobbying")
    assert "same sector" in lobbying.inner_text() and "same sector" not in page.get_by_role("region", name="Contracts").inner_text()
    assert page.evaluate("[...document.fonts].filter(f=>f.status==='loaded').length") == 2
    assert not problems, problems
    browser.close()
print("Design browser check passed")
