# FiscalIQ · Federal oversight prototype

Open **index.html** from the extracted folder. The bundled React dashboard runs offline. All 24 organization-year examples are fabricated. No reported real-world activity, agency figures or individual donor information is included. External footer links open official API documentation.

Select a calendar year, sector and financial measure. Choose an organization to inspect its trend, then open **Influence Explorer**. A solid link represents a stipulated fixture fact. Dashed links are unverified hypotheses. A shared topic or industry does not show that spending changed legislation or produced an award.

## Database and API

With PostgreSQL, the same interface runs on a FastAPI backend. It adds source records, revision history and a clickable graph in which every line opens the records behind it. The demo database is fictional and is loaded through the real connectors. If a refresh of a record fails its checks, the last valid record stays and is marked as an earlier reading. The **Contract recipients** panel checks each recipient against the total USAspending states and shows how much of its corporate family was reviewed. The **Investigations** tab saves evidence into cases, compares it and downloads reports with sources and hashes. Cases stay in your browser. See [backend guide](docs/BACKEND.md) for setup, decisions and limits.

## Developer workflow

Python 3.11+ is sufficient for fixture generation. The full test suite also needs requirements-dev.txt and PostgreSQL. Install Node.js 22+ and npm only to rebuild the interface.

```powershell
py -3 pipeline.py
py -3 -m unittest -v
npm ci
npm run build
```

The build type-checks the interface, bundles demo.json into app.js, and compiles `styles/` and the two embedded fonts into style.css. Rebuild after changing a fixture, a component or a style. Edit `styles/`, never style.css. Optional browser checks use Python Playwright with Chromium.

```powershell
py -3 -m pip install playwright
py -3 -m playwright install chromium
py -3 browser_smoke.py
```

## Interface

- `figures.ts` holds the arithmetic behind ranks, shares and changes. It uses exact cents. A percentage change is left out when its base is zero or negative, or when either year has partial coverage. The same rule applies to totals.
- `overview.tsx`, `trail.tsx` and `ui.tsx` are shared by the offline fixture and the API-backed app.
- `styles/base.css` holds every color, type and spacing token.
- `browser_design.py` checks widths from 320 to 1920, contrast, target sizes, keyboard use, hard cases, slow and failed requests, and the path from a filter to a printed report. Start the API on synthetic data first.
- Public Sans and Source Serif 4 are embedded as subsets under the SIL Open Font License. Nothing is fetched from another host.

## Data engineering

- pipeline.py generates deterministic integer-dollar fixtures. Each row is an illustrative organization-year aggregate. No source reports were downloaded.
- connectors.py defines offline adapter contracts with per-source allowlists and revision checks. Projected fields differ from source wire formats. See the [USAspending pilot](docs/SPENDING.md) for the first bounded transport, projection and review workflow. The `fiscaliq` package adds LDA, FEC and Congress.gov connectors, amendment handling and database loading.
- sql/schema.sql is the first migration and sql/migrations holds the rest. Apply them with `python -m fiscaliq migrate`. sql/queries.sql works on the result. Store public canonical URLs without keys or tokens. Keep test and production databases separate.
- The organization query sums each measure independently to avoid duplicating filings with many topics. Missing totals remain null. An affiliated PAC can be associated with multiple entities. Deduplicate by PAC transaction ID before computing cross-organization totals.

See [project charter and checkpoint](docs/CHARTER.md) for scope and sequencing.

See [USAspending pilot](docs/SPENDING.md) and the [publication gate](docs/PUBLICATION_GATE.md). Keep all real-data staging files outside this repository.

In the offline Influence Explorer, expand **Worked example: trace a cited bill to award records** for a separate fictional Meridian Vale case. Expand **Quarterly totals and reporting gaps** for exact amounts. Select an amount to see the award lines behind it. This case covers all loaded years and stays fixed when the overview filters change.

### Single-file preview

After `npm run build`, run `python build_preview.py`. Open `FiscalIQ_Demo.html` and select **Influence Explorer → Worked example: trace a cited bill to award records → Quarterly totals and reporting gaps**. A quarter amount opens the counted lines. The first quarter of 2023 has an excluded line you can inspect. This fictional preview cannot connect to a database, even when served over HTTP. Use the regular application for the API.
