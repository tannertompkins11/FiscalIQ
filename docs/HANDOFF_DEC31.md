# Handoff for independent review: 31 December 2026

Built on 8de7fa4 (PR #11), which contains your 676ba93. It answers priorities 1 and 2 of your 30 December audit. All stored data and tests are fictional. Nothing is approved, merged or deployed.

## Main finding

**USAspending's funding pages can repeat one row and drop another.** We read them by date, many rows share a date, and the source orders such ties differently on each page. Of 10 real multi-page awards, 3 came out wrong. In some sort orders the award's total still matched while account amounts were wrong. This probably explains the 0.5% mismatch of 29 December; that award was not captured again.

## What changed

| Area | Result |
|---|---|
| Reading funding rows | Rows are read by amount. A group of equal amounts that crosses a page is read again on a page that holds all of it. |
| Separate controls | New record `award_funding_control`: the source's own total for the award and for each account, covering rows with and without a fund code. |
| Stricter holds | An award that differs from its control in any account is held. So is a multi-page award without a control. |
| Scope of the stated total | `award_funding_scope` compares coded and uncoded rows each with their own total. Acceptance is **not** relaxed. |
| Resume check | Every saved page is read again at the end, not only the first and last. The loader refuses a capture whose pages were not all checked. |
| Interface | The Federal accounts panel counts the awards left out, by reason, without amounts. API 0.10.0. |

Ambiguous Senate references ("S 2226") are unchanged: counted, never read as a bill.

## Files

`sql/migrations/0021_funding_controls.sql` and `tests/test_funding_controls.py` are new. Changed: `spending.py`, `journal.py`, `ingest.py`, `records.py`, `reconcile.py`, `api.py`, `cli.py`, `synthetic.py`, `live.tsx`, `casefile.ts`, `benchmark.py`, `browser_live.py`.

## Verification

- 348 Python tests on PostgreSQL 16, none skipped: the earlier 330 and 18 new. Modules ran in parallel. 19 Node tests passed.
- The four browser scripts passed, and so did the smoke check on the single-file preview. Chromium only.
- Upgrade from 8de7fa4: all 106 earlier tables and views kept their contents except `quality_check`. A second migration applied nothing. Reconciliation passed on the upgraded and on a fresh database.
- The 32,000-action benchmark had zero differences in six second calculations. The funding request went from 0.19 s to 0.36 s.
- Live, read-only: 26 real awards captured with the new connector, 10 of them multi-page. All matched the control in every account. Details are in `BACKEND.md`.

**Older tests I changed.** The fictional source now serves pages by amount and scrambles ties, as the real one does, so page positions, request counts and revision counts in `test_exact_sources.py`, `test_journal.py`, `test_review_dec29.py` and `test_funding.py` moved. The date-order refusal became an amount-order refusal. One fictional award (Juniper Delta, 2025) now states a total for coded rows only, so it is held and its funding left the demo totals.

## Limits

- Multi-page awards loaded before this version are held until captured again.
- The control names accounts, not activities, periods or codes.
- More than 100 rows of one equal amount cannot be read safely. Such an award is skipped and counted.
- A full reread doubles the requests of a resumable capture.
- An edit undone between the two reads would not be seen.
- The live sample was picked by size rank, not at random, and does not show how common the fault is.
- www.fec.gov, www.govinfo.gov and www.congress.gov are blocked here. The filed Form 3X and enacted-text checks stay open.

## Please decide

**Should `coded_only` awards count?** In the live sample 15 of 26 awards were held only because the stated total leaves out rows without a code. For all 15 both parts matched separate totals. I suggest admitting an award when its control matches in every account and its coded rows match the stated total. I did not change the rule.

## Please audit

1. `_funding_rows` in `spending.py`: can any row still be read twice or missed?
2. `funding_control_failure` and its place in `funding_line`: does any total bypass it?
3. Whether `control_missing` should also hold single-page awards.
4. The wording of the held reasons in `live.tsx`.

## Next

1. Apply your decision on `coded_only`, then recapture the approved multi-page awards.
2. Check the other paged lists for ties: recipient families, fund-code accounts and contract search. Search is already compared with each award's history.
3. Consolidate the open pull requests. `main` still holds the first prototype.
