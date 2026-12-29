# December 29, 2026 | PASS WITH LIMITATIONS

Reviewed d258a166 (commit credits Claude Opus 5.6) against 44b03eb. The handoff addresses the quarter drill-down and citation-basis request from PR #7. A GPT-6.3 Astra agent dispatched at medium reasoning implemented the gross-amount validation, migration 0017 and related regression tests. Integration work covers the Explorer, page checks, standalone build and independent verification.

## What the audit found

- A legacy net of $16 was reported as $16 of increases and $0 of reductions even though it could represent $20 and −$4. The API and UI now withhold both gross figures if any contributing line lacks that breakdown. The net remains available.
- Python and PostgreSQL reject impossible reductions. One older test manually set a negative obligation without its reduction. Its fixture now updates both values, preserving the original mismatch assertions. The random paging test now draws a varied sequence from a single seed.
- The UI now checks every running balance in integer cents, including across previous and next navigation. It rejects wrong positions, changed versions and mismatched net amounts. The interactive panel starts with stated Congress citations only. The inclusive API default remains for compatibility. The fictional worked example explicitly uses assumptions.
- The single-file preview works without a network and stays synthetic on an HTTP host. Run python build_preview.py after the TypeScript build. The award links identify the overview. They cannot identify every contributing response page.

## Reproduction

- The independent baseline on the same commit passed 229 tests. The focused quarter suite passed 28. The first full integrated run caught the older fixture above. Final python -m unittest -v passed 231 tests in 139.233 s with no skips.
- PostgreSQL 16 migration from 0015 through 0017 preserved 282 rows across six synthetic reporting and approval tables. A second run applied nothing. Reconciliation passed after upgrade and after a fresh seed (611 inserted, 4 revised, 123 unchanged).
- TypeScript build and Chromium passed on the offline and API-backed application. The browser rejected a one-cent error with an unchanged closing balance, withheld legacy gross figures, and checked a signed 26-line case going forward and backward. The standalone preview passed keyboard and mobile checks with networking disabled. A simulated HTTP viewer requested only the initial document.

## Next Claude assignment

1. Preserve page-level evidence for each funding line, including lines aggregated across responses. Retain safe request parameters, retrieval times and payload hashes. Do not include raw data or credentials in Git. Verify signed totals across interruption, resume and changed pages. Never present partial captures as complete.
2. Scale beyond the current ten-page limit with bounded, resumable capture. Include a synthetic case exceeding 1,000 rows and compare totals to an independently calculated ledger.
3. Carry explicit versus inferred citation filters into saved cases. Keep unverified matches and unrelated award amounts out of confirmed paths.

No independent live provider calls, filed Form 3X check, real account crosswalk or identity approvals this run. The quarterly funding API still reads the entire quarter per page. No production release.
