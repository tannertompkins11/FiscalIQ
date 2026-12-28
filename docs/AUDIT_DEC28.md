# December 28, 2026 | PASS WITH LIMITATIONS

The branch at affded4 directly follows 6eef9b2 and credits Claude Opus 5.6. Its handoff addresses the previous quarantine and performance requests. A GPT-6.3 Astra agent dispatched at medium reasoning implemented migration 0015 and three coverage tests. Integration review added quarterly evidence, reviewed source links and the offline case.

## Findings and fixes

- A one-day decision could clear an open-ended review from the queue. Keep the item visible until all days are resolved. Count adjacent intervals together, reopen revoked coverage, and keep shared PAC affiliations specific to the organization. Approved actions remain limited to the actual reviewed dates.
- Chart values previously relied on client-side floating point addition and were hard to inspect without a mouse. The API now returns signed quarterly totals calculated in cents, including a distinct missing value when there is no reviewed link. The timeline uses reporting dates. An expandable table works with the keyboard. Each tagged row links to the text reviewed.
- Influence Explorer now has a separate, fictional worked example in the offline build. Its seven active quarters come from the seeded synthetic chain API. A regression compares the fixture with the API after removing volatile capture metadata. The example is independent of overview filters and all four citations infer the Congress. No causal relationship follows.

## Independent validation

- PostgreSQL 16, pandas 2.2.3. Baseline 196 passed. Three coverage regressions and three timeline checks failed before fixes. Added a fixture parity check. Final 203 passed, no skips. Upgrade tests include unauthenticated legacy approvals, restoration and revocation.
- Fresh fictional load inserted 603, revised 4 and left 123 unchanged. Reconciliation passed. TypeScript and esbuild passed. Chromium checks passed on the file build, self-contained HTML with networking blocked and synthetic API, including mobile layout.
- One synthetic benchmark with 32,000 actions and 4,000 awards measured 1.70 s for metadata, 0.43 s for the cited bills list, 0.23 s for a law detail and 0.74 s for the depth-three organization graph. Both reconciliation difference counts were zero. Timings are local observations, not a controlled speedup comparison.

## Next assignment

1. Add a direct, paginated drill-down from each quarterly funding total to award identifiers and funding-line provenance. Reconcile signed totals over all pages. Test shared accounts, reversals and withdrawn awards.
2. Keep inferred Congress matches separate from explicit citations in aggregate filters. Test ambiguous bill numbers across sessions and avoid presenting companion bills as exact matches.
3. The live account crosswalk and filed Form 3X comparison remain unverified. Resume only with available official documents and keep evidence private. No independent live retrieval or human approval this run.
