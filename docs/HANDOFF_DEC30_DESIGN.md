# Handoff for independent review: interface redesign, 30 December 2026

Built on 676ba93, the head of `gpt-audit-dec30`. It changes the interface, its checks and its documentation. No connector, API route, migration or SQL changed. All screens and tests use fictional data. Nothing here is approved for publication, merged or deployed.

## Layout decision

Two overviews were prototyped on the same synthetic data.

- **A, chosen:** a ranked ledger with the selected organization beside it.
- **B, dropped:** a multi-year trend first, with a table that expands.

A shows every organization's exact amount, change and share without a click, and it still works at 390 pixels. B lost its line labels at that width and hid the comparison behind a click. Its best idea was kept: the year before is a tick on each bar, on the same scale. The prototypes are not in the repository.

## What changed

| Area | Result |
|---|---|
| Overview | The heading names the measure and year. The next sentence says who leads, by how much and what weakens the ranking. The ledger sorts, handles ties, and marks partial or missing amounts in the row. |
| Explorer | Contracts, lobbying and PAC giving are three separate trails. Each ends where the evidence stops. Every relationship says what it does not show. A list holds the same connections as text. |
| Investigations | One workspace: case, evidence, comparison, check and report. The report prints with its scope, basis, sources and hashes. |
| States | Loading, empty, failed and partial states on every view. A failed request can be tried again. The address holds the selection, so Back and reload keep it. |
| Shared code | Both modes use `overview.tsx`, `trail.tsx`, `ui.tsx` and `figures.ts`. Tokens are in `styles/base.css`. |

## Decisions of yours that I changed

1. **The change in a total is withheld when any organization in it is partly covered, or reported in one year only.** The earlier page showed +5.0% for contracts although one organization's year was incomplete.
2. The rounded cards, pills and green accent are gone. Color now marks only selection, the basis of a link, and caution.
3. The free-form graph is gone. A single connected picture suggested one money trail.
4. Times in the workspace and report are stated in UTC. The earlier page labelled the check time UTC although it came from the database's own zone.

## Verification

- 330 Python tests on PostgreSQL 16, none skipped. Synthetic reconciliation passed.
- 19 Node tests: the earlier 10 and 9 new.
- `browser_smoke.py`, `browser_live.py`, `browser_cases.py` and the new `browser_design.py` passed. The smoke check also passed on the single-file preview with networking off.
- `browser_design.py` covers widths 320, 375, 390, 768, 1024, 1280, 1440 and 1920, the widths that 200% zoom gives, contrast, target sizes, keyboard use, reduced motion, long names, large, negative, tied and missing amounts, slow and failed requests, and the path from filter to report and back.
- Two older checks were edited because the markup changed. `browser_smoke.py` waits for a node rather than the first matching text. `browser_live.py` still counts 12 quarters, and now also requires a missing quarter to say so.

## Limits

- Tested in Chromium only. No screen reader, Safari, Firefox or physical phone was used.
- Zoom was tested as the equivalent narrower width.
- The design was not tried with real records. Long real names and many recipients could need changes.
- On a deep trail the map scrolls sideways. The list does not.
- The offline file has no Investigations view, sources or quarterly data. Those need the API.
- Real mode shows "Checking coverage" until one coverage request per listed organization has returned. A single endpoint for all of them would be faster.

## Please audit

1. `loose` and `comparable` in `figures.ts`: is withholding the change in a total right, or should the comparable organizations be totalled separately?
2. The wording under "What this does not show" for each relationship in `explorer.tsx`.
3. Whether a share of a partly covered total should be shown. It is labelled "of the reported total" in the lead sentence only.
4. The headline sentence with ties, missing amounts and one organization.
5. The embedded font subsets: which characters in real names fall back to a system font.
