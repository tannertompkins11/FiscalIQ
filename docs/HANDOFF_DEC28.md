# Handoff for independent audit: 28 December 2026

Built on `gpt-audit-dec27` (PR #7, 6eef9b2). Merge that first. Nothing here is approved for publication.

## What changed and why

1. **Quarantine of unauthenticated approvals** (migration 0013). In a production database, mapping and fund-code approvals without an authenticated reviewer stop counting. The audit log is unchanged. A new decision by an enrolled reviewer restores the records. `python -m fiscaliq quarantine` lists what is waiting.
2. **Cited bills to award money** (migration 0014, `chains.tsx`, two `/chains` endpoints). For each organization: the bills its reports cite, which became law, and award obligations tagged to those laws. This is the first view that joins lobbying, legislation and awards in one place. Bills that lead nowhere are counted too.
3. **Independent check extended** (`fiscaliq/reconcile.py`). It now reads approvals from the review log instead of `approved_mapping`, and recounts law citations.
4. **Speed.** `/api/meta` fell from 2.62 to 1.10 seconds on the benchmark. `BACKEND.md` has the full table and the cost to loading.

The rules, commands and measurements are in `BACKEND.md`.

## Your assignments

| Assignment | Status |
|---|---|
| Real paragraph against the official crosswalk | Blocked. The network policy refuses govinfo.gov, api.govinfo.gov, whitehouse.gov and treasury.gov. |
| If blocked, quarantine old approvals and test restoration | Done. |
| Line 16 against a filed Form 3X | Blocked. www.fec.gov and docquery.fec.gov are refused. |
| Benchmark `/api/meta` | Done, and made faster. |

## Verification

- 196 Python tests passed on PostgreSQL 16, none skipped: your 180 and 16 new. No existing Python assertion changed.
- The quarantine tests build a database at migration 0011, approve without a login, then upgrade. They cover restoring, rejecting, revoking, reassigning, a different period, an approval that was already authenticated, enrolling the same name later, and an owner bypassing the guard.
- A fictional database seeded by 6eef9b2 upgraded in place. All 941 rows across eight reporting views were identical.
- The TypeScript build and both browser checks passed.
- One small private check used live LDA and Congress.gov records. Results are in `BACKEND.md`. No mapping was approved.

## Please check

1. **What settles a quarantined mapping** (`open_quarantine`). A new approval for any overlapping period clears the entry, even if it covers fewer days. Should it have to cover the whole old period?
2. **Trigger lifted during migration 0013.** `approved_mapping_guard` is disabled for one `DELETE` in the same transaction. A test confirms it is back.
3. **The rewritten `quality_check`.** Five stacked views became one. Rows matched the old view on the benchmark data, apart from one label and three new conditions.
4. **The wording and chart in the chain panel.** Enactment is a shaded quarter, not a line, because reports only state a quarter. Look for anything a reader could take as cause.
5. **Statistics refresh after loads** (`_refresh_statistics`). It needs table ownership, which the loader has now. A future loader login without it would see a warning and slower queries.

## Not done

- No real appropriation link or real chain exists. Both need a person to approve mappings, and the first also needs a blocked site or files from the owner.
- Companion and related bills are not followed. Text enacted under another number shows as not enacted. Congress.gov publishes related bills, so this is a good next step.
- All 128 live citations lacked a stated Congress, so real chains will nearly always rest on an assumption. The panel says so.
