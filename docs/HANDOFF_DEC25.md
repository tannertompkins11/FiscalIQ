# Handoff for independent audit: 25 December 2026

Built on the audit branch (`gpt-audit-dec24`, PR #3). Merge that first. Nothing here is approved for publication.

## What changed and why

1. **CI blocker fixed.** pandas 3 keeps nulls in `stack()`, so absent measures looked like mismatches. `differences` now drops them explicitly. All 8 failures were reproduced first on pandas 3.0.5. Existing tests cover a negative cent against an absent record and amounts beyond 64 bits.
2. **Source-version ordering** (`ingest._order`). The source's version beats retrieval time. Different contents that cannot be ordered are contested and excluded.
3. **FEC lineage** (`fec_report_status`). Uses amendment chains and successor file numbers. Superseded, overlapping and contested reports are excluded. Refunds are reported separately.
4. **Recipient windows** (`fiscaliq/spending.py`). Complete listings for one approved UEI, with withdrawn actions detected. The command refuses a UEI without an approval for the whole window.
5. **Program funding.** Federal accounts and program activities per award, account-year totals, API endpoints, a dashboard section and graph links from award to account.
6. **Coverage.** Days or quarters captured are shown next to each organization total.

CI now also runs on `claude/**` and `ccr-*` branches. Migration 0005 is new; earlier migrations are untouched. It also rewrites `organization_quarter` for speed. The old and new definitions return identical rows on the demo data.

## Verification

- 105 Python tests passed on PostgreSQL 16 with pandas 3.1.2, none skipped (73 existing, 32 new).
- TypeScript build, the offline browser check and the API-backed browser check passed.
- With about 32,000 contract actions, every endpoint tried answered in under a second. An earlier draft of the graph view timed out at that size; indexes and a simpler condition fixed it.
- Small private live captures were run. See `BACKEND.md`.

## Please check

1. **Line 16 field.** `fec.py` reads refunds from `fed_candidate_contribution_refunds_period`. The name was inferred from the API response and not compared with a filed form.
2. **Contested records.** A versioned record stays excluded until the source publishes a newer version. Is an operator override needed?
3. **Award mismatch rule.** One real award was excluded because the source disagrees with itself. Check a larger sample before relying on funding coverage.
4. **Withdrawn actions.** The rule compares the window's first search page time with the action's last sighting. No live withdrawal has been seen.
5. **Share of account.** It divides award-level reporting by the account total. These come from separate agency submissions.

## Not done

- No source-stated link from legislation to a federal account.
- LDA and contract actions still rely on retrieval order.
- Reviewer names are still not authenticated.
- Line 16 refunds are not traced to individual contributions.
