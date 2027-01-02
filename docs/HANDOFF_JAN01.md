# Handoff for independent review: 1 January 2027

Built on e54aeba (PR #12, your 31 December audit). It answers items 1 and 2 of that audit and part of item 3. All stored data and tests are fictional. Nothing is approved, merged or deployed.

## Main finding

**Contract search could lose an award without any check noticing.** We read it by date, and the source orders rows with equal dates differently on each page. On 356 real rows at 70 a page, 3 came twice and 3 never came. A lost row of an award we had seen was caught by that award's history. An award whose only row was lost was not caught if the repeated row belonged to a related recipient. The new test for this shows the old code accepting an incomplete window.

## What changed

| Area | Result |
|---|---|
| One reader for lists with ties | New `paging.py`. Contract search, award histories, recipient families and funding rows use it. |
| Contract search | Read by amount and compared with the source's own row count. If too many amounts are equal, the dates are halved. |
| Recipient families | A zero-dollar member lost in a tie is now found, and so is a named member hidden behind a row without an identifier. Multi-page listings are read twice. |
| Fund-code accounts | Sorted by a unique identifier, so no ties. Order, full pages and totals are now checked. |
| Refused refreshes | New table `withheld_refresh`, views `refresh_standing` and `organization_refresh`. The last valid record stays in use and is marked as an earlier reading. |
| Where it shows | `fiscaliq refreshes`, `queue`, `law-queue`, two quality checks, `/api/organizations/{id}/refreshes`, and three places in the dashboard. API 0.12.0. |
| Second calculation | `reconcile` and `export` work out the refused refreshes in Python and compare them with the view. |

**A rule to check:** a list that moved while being read still stops the capture, because a retry is the answer. A steady contradiction is withheld by name, and the other records in the batch go on. Before, one bad family stopped all 60.

## Verification

- 384 Python tests on PostgreSQL 16, none skipped: the earlier 355 and 29 new. Modules ran in parallel. 21 Node tests passed.
- 14 of the 16 paging tests fail against the readers of e54aeba.
- The four browser scripts and the single-file preview check passed. Chromium only.
- Upgrade of a seeded e54aeba database: yearly totals and funding lines were identical before and after. A second migration applied nothing. Both the upgraded and a fresh database reconciled.
- The 32,000-action benchmark ran with zero differences in its six second calculations. It has no refused refreshes in it, so the new views are not timed under load.
- Live, read-only: see `BACKEND.md`, "Live check of contract search and other lists". One large window ran out of time, and no multi-page family of a real parent was tested.

**Older tests I changed.**
- `test_recipients.py`, `test_laws.py` and `test_funding.py`: where the source contradicts itself, they now expect a named refusal with no record, not an exception. In the window test, the extra action now sits in date order; a separate case covers one out of order.
- `test_recipients.py`: the two-page family test now uses full pages.
- `test_api.py`: `test_unapproved_entities_never_appear` looked for the bare digits 2077 and failed once because a timestamp contained them. It now looks for the quoted identifier.

The demo now includes two refused refreshes, both for Meridian Vale in 2025. They change no total.

## Limits

- Some tied groups fit no page size, even groups smaller than a page. They are withheld.
- Drift in funding rows leaves no entry, because no file is written.
- A saved case does not yet say that an item comes from an earlier reading.
- Windows captured before this version were not checked against the source's count. Recapture those with more than 100 search rows.
- The capture needs one more request per window, and twice the requests for a multi-page family.

## `coded_only`

Unchanged and still excluded. The USAspending glossary says `Q` is the default code for funding that is not for a disaster or emergency. So a row without a code is one where none was reported. Neither the glossary nor the data dictionary says which rows `total_account_obligation` covers. I found no official basis for admitting these awards.

## Please audit

1. `ordered` in `paging.py`, above all the early stop used for award histories.
2. `_members` in `recipients.py`: is a listing without repeated identifiers proof enough when a tied group fits no page?
3. `refresh_standing`: should an equal reading time clear a refusal? It does not now.
4. Whether `organization_refresh` shows anything about an unapproved recipient.

## Next

1. Mark items from an earlier reading in saved cases and reports.
2. Recapture multi-page windows, and test a real family of several pages.
3. Consolidate the open pull requests. `main` still holds the first prototype, and eleven are open.
