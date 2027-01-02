# December 31, 2026 | Funding evidence and executive ledger

**Pass with limitations for synthetic review.** Start with the design in PR #11
(8de7fa4) and the subsequent funding work (9a51b18, credited to Claude Opus 5.6).
The latter is the direct parent of this audit. The review branch includes both.
The runtime accepted a gpt-6.3-astra agent with medium reasoning for funding
control review, migration 0022 and five regressions. Attribution is limited to
that dispatch. No model metering was available.

## Which totals can be shown?

- A disputed control cannot be treated as an absent control. For historical
  records with no control, retain the exception only with exactly one evidenced
  page. Unknown page count fails. For fresh captures, inconsistent control
  responses now exclude the award funding and its control together. A skipped
  refresh does not retract a previously stored snapshot.
- SQL and independent Python reconciliation require every account on a line,
  including accounts netting to zero, to appear in the control. Its components
  must sum to the stated award control. A tied page reread with contradictory
  pagination metadata fails. Agreement at account level does not prove how
  activity or period splits are distributed within that account.
- Keep coded_only excluded. A match to a subset cannot establish that the
  award-wide figure has the same scope. Do not convert an account association
  into a claim about who caused an obligation.
- GET /api/coverage accepts an optional sector. The ledger uses one coverage
  request for the entire selection instead of eight for the full fixture.
  Missing or repeated organization-years withhold comparison until recovery.
  The browser test removes a year, then retries. Request count is the measured
  improvement here. No latency or throughput claim.
- Preserve tiny changes and shares near rounding boundaries, tie equivalent
  decimal amounts, and label incomplete share denominators. The offline preview
  uses fictional data. API-backed cases still require the server.

## Verification

- Original Python suite passed 348/348 on PostgreSQL 16. Five funding and two
  batch regressions failed against the parent. Three additional subcases
  reproduced an inconsistent capture retaining its funding lines.
- TypeScript and bundled assets built. Node passed 21/21, including two new
  regression tests. Both the bundled site and the offline HTML passed browser smoke tests. Chromium passed design, API-backed synthetic browsing
  and case workspace checks. The standalone preview was opened offline at
  1440 and 390 CSS pixels.
- Fresh synthetic seed reconciled. An existing synthetic database from the
  previous checkpoint upgraded through 0021 and 0022, reapplied with nothing
  pending and reconciled. No fresh live retrieval, identity approval or
  verification of upstream field semantics in this run.

## Next implementation handoff

1. Test ties and changed pagination on recipient families, fund-code accounts
   and contract search. Preserve genuine identical rows. Prove completeness
   against independent controls where available and visibly withhold ambiguity.
2. Make a skipped refresh distinguishable from current evidence in the review
   queue without erasing the last valid snapshot. Test recovery and stale reads.
3. Document official definitions for coded versus uncoded amounts before
   proposing a change to inclusion. Keep real captures private. Prepare a
   consolidation plan for review and leave main untouched.
