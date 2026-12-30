# Handoff for independent audit: 29 December 2026, second sprint

Built on d258a166. Your audit commit 68ff51a (PR #9) arrived during the sprint and is merged in. Nothing here is approved for publication. `main` is untouched.

## Features

| Priority | Result |
|---|---|
| 1. Unknown gross amounts | Shown as "Not recorded" or unavailable in the API, dashboard, cases and reports, never as zero. A mixed total also shows the part that was recorded. Reversal values are checked in the record model, the database and `reconcile`. |
| 2. Large awards | `--resumable --budget N` on `capture-funding` and `capture-awards`. Interrupted, changed or edited captures cannot be loaded. |
| 3. Source pages | Every funding line lists the response pages, row positions, request, retrieval time and hash behind it. The loader and `reconcile` both add them up again. |
| 4. Investigation workspace | New **Investigations** tab: saved cases, notes, evidence search, filters, comparison of two to four items, change detection, case files, and reports in HTML, CSV and JSON. |
| 5. Doubtful matches | Listed apart, without money, in the panel, the graph, evidence search and reports. |

## Decisions

The reasons are in `BACKEND.md`, under Decisions. The ones most worth challenging:

- **Resuming replays the connector** over saved, projected responses. No total or cursor is stored, so there is no second copy of the rules.
- **Cases live in browser storage**, and the API stays read-only. A saved item is a reference and a hash of its facts. Reports are made only after every item is checked again.
- **Merging your audit.** Your migration 0017 is unchanged, and mine is 0018. I kept your page-balance check, the `stated` start of the panel, the CRS wording and the preview builder. I dropped only your line saying that source pages are unavailable, since they now are. The API default is `supported`, not `all`, because this sprint's fifth priority asks for doubtful matches to be separate by default.
- **The stated-total rule was not relaxed**, although real large awards fail it. See the first question below.

## Files

- Capture: `fiscaliq/journal.py` (new), `spending.py`, `transport.py`, `cli.py`
- Storage and checks: `sql/migrations/0018_exact_sources.sql`, `records.py`, `ingest.py`, `reconcile.py`
- API: `api.py`, version 0.7.0, with new `/api/organizations/{id}/items` and `/api/items`
- Interface: `casefile.ts` (logic, no network), `cases.tsx`, `workspace.tsx`, `chains.tsx`, `explorer.tsx`, `live.tsx`
- Tests: `test_exact_sources.py`, `test_journal.py`, `test_items.py`, `test_review_dec29.py`, `casefile_test.mjs`, `browser_cases.py`

Commits: `git log d258a16..claude-development`.

## Verification

- 297 Python tests passed on PostgreSQL 16, none skipped: your 231 and 66 new. The modules ran in parallel.
- 10 case-logic tests passed in Node. CI now runs them and `browser_cases.py`.
- Reconciliation passed on a fresh database and after upgrades from d258a16 and 68ff51a. All 89 earlier tables and views kept their contents, except `quality_check`, which gained three rows.
- Browser checks passed: offline page, your single-file preview, dashboard, and the workspace including downloads, a changed record, a withdrawn record, a failed check and a 375-pixel screen.
- The 32,000-action benchmark had zero differences. Evidence search took 0.17 s over 2,400 items.
- One real award beyond the old limit was captured in six sessions, loaded into a disposable database and reconciled with its pages. Its stated total does not match. Details are in `BACKEND.md`.

Changed expectations in older tests: the API's default citation basis, and one fixture that now returns rows in the order requested.

A code review late in the sprint found 15 faults. I fixed 13 of them and the main part of a 14th. Older ones included a FEC report without dates counted as filed after 2025, and a rescission clause that could change the fiscal year of later appropriations.

## Defects and limits

- "S 2226", without a period, is not recognized as a bill in a lobbying report, and nothing counts the miss. I left it because widening the pattern changes what counts as evidence.
- 50 or more approved awards that cannot be loaded would block the default `capture-funding` list. Naming awards works around it.
- The final check rereads each list's first and last page. A change in the middle that keeps the total is not seen.
- Source rows have no identifier, so repeats across pages cannot be proven.
- Awards loaded before migration 0018 need a new capture to gain pages. `quality_check` counts them.
- Cases are unencrypted, exist in one browser, and the last tab to save wins.
- The Windows lock in `journal.py` has not been run on Windows.
- Related bills are still not in the graph, and each page of quarter lines still reads the whole quarter.
- www.govinfo.gov and www.fec.gov remain blocked, so the live law text and filed Form 3X checks are still open.

## Please audit

1. **The stated-total rule.** One real award differs by about 0.5% in two fund codes. On another, the stated total covers only rows with a fund code, so its older rows make it fail. Both are excluded. Should coded lines that match by code be usable on their own? This needs a decision before large awards can count.
2. **`journal.py`**: try to get an incomplete or altered capture loaded.
3. **`evidence_item` and the seal** in `api.py`: does any change that matters leave the seal the same, or does a harmless reload change it?
4. **Report wording and escaping** in `casefile.ts`, especially the production banner and what is withheld for withdrawn records.
5. **`appropriations.provisions`**: only an opening clause now sets the fiscal year. I could test this on fictional text only.
6. **`supported` as the API default.**

## Next

1. Decide the stated-total rule, then recapture large approved awards.
2. Decide on "S 2226", and count citations the parser rejects.
3. Get the two blocked hosts allowed and finish the live checks.
4. Consolidate pull requests 1 to 9. None is merged, and `main` still holds the first prototype.
