# December 30, 2026 | Recipient evidence audit

## Scope

Reviewed the five commits after 68ff51a through 3c7c0b3 (commit credit to Claude Opus 5.6). The second December 29 handoff addresses the page provenance and resumable capture requests. The next handoff adds recipient profiles, family listings and annual checks. A delegated GPT-6.3 Astra run at medium reasoning implemented profile screening and seven privacy tests. The integration audit covers API disclosure, SQL, reconciliation, Explorer wording and independent tests.

## Findings and changes

- A single pending recipient's obligations were visible directly and recoverable by subtracting approved dollars from the family total. API 0.9.0 removes that total and unidentified dollars. Only fully approved members of the selected organization have group amounts. Other groups display counts and “Withheld”. The internal review database still holds identifiers and amounts.
- The source documents a search result. Its rows do not state who owned the recipient or identify the parent on each action. Migration 0020 marks these edges inferred and removes amounts from their explanations. Each endpoint needs a single organization covering the entire calendar year, including contiguous approvals. Separate organizations can appear in one search without sharing totals.
- The annual comparison now distinguishes a missing recipient in a populated search from an empty, zero-dollar search. A partial approval hides annual source dollars. Incomplete windows have no calculated difference. SQL and the independent Python calculation enforce the same rules.
- A generic business label alone cannot establish legal form. New captures reject conflicting person classifications and discard incidental names on parents and search rows. Prior private records require separate review. An identifier can still identify a person.
- Keep the existing per-row cent allowance for source rounding as a capture check only. The separate annual comparison retains a single cent of tolerance. Do not relax large-award checks on this basis.

## Validation

The unmodified head passed 320 Python tests. Three new API checks failed before the changes. All 33 focused recipient and privacy tests passed after the changes. The TypeScript build and all 10 Node case tests passed. Chromium exercised the self-contained demo offline at desktop and mobile sizes, the synthetic API dashboard and the Investigations workspace. The offline file does not provide the database-backed workspace.

Upgrading the previous synthetic checkpoint through 0018–0020 preserved 72 actions, 120 lobbying rows, 51 PAC rows, 8 law funding rows, 5 appropriation rows and 26 approvals exactly. A second migration applied nothing. Both upgraded and freshly seeded databases reconciled.

**PASS WITH LIMITATIONS for synthetic review.** The full PostgreSQL suite passed 330 of 330 tests with no skips. The final focused rerun and browser assertions verified the revised panel. The benchmark loaded 32,000 synthetic actions across 4,000 awards. All five independent comparisons reported zero differences. The recipients query took 0.08 seconds and a three-step organization graph took 3.04 seconds in this run. These timings do not predict production performance.

## Next implementation handoff

1. Harden resume verification against a changed middle page with unchanged endpoints and sums. Test interruption and signed offsetting edits. Keep partial and disputed results out of reports.
2. Capture separate controls for coded and uncoded funding rows and prove the source's scope before changing acceptance. Keep ambiguous Senate references outside confirmed links.
3. Verify a filed Form 3X against its API fields and an enacted provision against an official account crosswalk when access permits. No live checks were repeated here. No production approval, publication or merge.
