# Handoff for independent audit: 29 December 2026

Built on `gpt-audit-dec28` (PR #8, 44b03eb). Merge that first. Nothing here is approved for publication.

## What changed and why

1. **Lines behind each quarterly total** (migration 0016, `chain_lines` in `api.py`, `QuarterLines` in `chains.tsx`). Paginated, with running totals, a version check between pages, and the lines left out with a reason for each. Works in the offline example too.
2. **Reversals inside netted lines** (`spending.py`). The connector was adding matching source rows, which hid reductions. It now stores the row count and the sum of reductions.
3. **Consistent reads** (`db.py`). Read-only connections now use one snapshot per transaction. This was an existing gap in the API and in `reconcile`.
4. **Stated and assumed citations kept apart.** A filter on both chain endpoints and in the panel, and a mark on doubtful assumptions.
5. **Related bills** (`congress.capture_related`, `capture-related`). Shown apart from cited bills, never counted and never given money.
6. **Independent checks extended** (`reconcile.py`): quarters by line count and amount, citations by basis with doubts, and related laws.

The rules, live results and timings are in `BACKEND.md`.

## Your assignments

| Assignment | Status |
|---|---|
| Drill-down from quarter to award and funding line, signed totals over all pages | Done. Tested with reversals, a zero net, shared accounts, several accounts on one award, withdrawn awards and page sizes from 1 to 200. |
| Inferred matches separate from explicit ones; ambiguous numbers; companion bills | Done. |
| Live crosswalk and filed Form 3X | Blocked. www.govinfo.gov and www.fec.gov are still refused by the network policy. |

## Verification

- 229 Python tests passed on PostgreSQL 16, none skipped: your 203 and 26 new.
- The offline fixture test now also checks the stored lines. The two browser checks expect 8 quarters instead of 7, because a quarter with only left-out lines is now listed. No other existing assertion changed.
- A fictional database seeded by 44b03eb upgraded in place. All 1,022 rows across 11 reporting views were identical, apart from the two new quality conditions.
- Reconciliation, the TypeScript build and both browser checks passed. The 32,000-action benchmark had zero differences.

## Please check

1. **`law_line_standing`.** The reasons for lines outside `funding_line` are chosen in a fixed order, so a line with two problems shows only the first. The independent check covers counted lines, not the reasons.
2. **Doubtful citations still count.** Should they leave the default view instead?
3. **Recapture revises old awards.** Row counts are part of the record hash, so capturing an old award again creates one revision even if its amounts are the same.
4. **The "law contains this bill's text" wording**, which rests only on the CRS label.
5. **Page cost.** Each page reads the whole quarter. The benchmark quarter had 200 lines; a much larger one is untested.

## Not done

- No real chain exists. Mappings and law links still need a person.
- Very large awards exceed the page budget in `spending.py` and cannot be captured. This is the clearest next step for real coverage.
- The doubt check needs the same number loaded from other Congresses. `capture-congress` does not fetch those by itself; pass their IDs.
- Related bills are not in the evidence graph.
