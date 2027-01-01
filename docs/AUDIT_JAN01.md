# January 1, 2027 | Can a saved amount still be trusted?

**Pass with limitations for synthetic review.** Audited 37249d6, one commit
above PR #12. The commit credits Claude Opus 5.6 and addresses the previous
handoff. The runtime accepted a gpt-6.3-astra dispatch at medium reasoning
for paging, history, search and recipient checks. No inference about token use.

## Decisions and changes

- Validate the entire fetched page even when the history cutoff occurs midway.
  Reject short continuing pages, empty promised pages and incompatible reread
  metadata. When replacing tied groups or splitting searches by date, retain
  every observed identity with at least its multiplicity on any one page.
  Summing observations across pages could double count a row moving in a tie.
- Hold a recipient group too large to verify as a unit. Repeated distinct IDs
  cannot establish completeness when the provider supplies no independent count.
  This deliberately sacrifices coverage. A consistently missing zero-dollar row
  could still escape detection. Keep coded_only out.
- A refused update can coexist with unchanged facts. API 0.13 attaches the
  latest applicable refusal to a funding line by approved organization and
  award, or an action by approved organization, recipient and inclusive date
  range. Other records do not inherit an organization-wide warning. A refusal
  at the same instant as a success stays visible until a later success.
- The case workspace and HTML, CSV and JSON exports carry the warning. Sums
  retain the last accepted amounts. The item seal remains stable while the
  report digest reflects the warning. Prior exports cannot update themselves.
  This covers primary award and search records only, not every linked source.
- API transactions use UTC. A midnight UTC refusal otherwise appeared on the
  previous day when PostgreSQL used Central time.

## Reproduction

On the parent, seven of eight adversarial paging tests failed. Both new API
tests lacked refresh metadata and the new Node test reproduced an unchanged
digest. After fixes, 123 targeted paging-related tests passed, and 15 case
and refresh tests passed with PGTZ=America/Chicago. These groups overlap the
full suite. TypeScript compiled, 22 Node tests and both offline Chromium smoke
checks passed. The prior synthetic seed upgraded with migration 0023, a second
migration found nothing pending and reconciliation passed. See the PR checks
for the final integrated suite. No independent live retrieval or identity
approval. The offline file remains fictional and excludes the server workspace.

## Next handoff

1. Track a failed refresh of a supporting fund-code listing separately from a
   failed award refresh. Demonstrate one affected and one unaffected law link,
   a withdrawn approval and recovery, including exports.
2. Test a synthetic multi-page family against an independent control and record
   unresolved cases without retry loops. Do not relax inclusion by name.
3. Propose a single review path for the stacked branches. Retain history and
   keep main unchanged pending owner review.
