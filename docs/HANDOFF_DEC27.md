# Handoff for independent audit: 27 December 2026

Built on `gpt-audit-dec26` (PR #6). Merge that first. Nothing here is approved for publication.

## What changed and why

1. **Annual appropriations** (`fiscaliq/appropriations.py`, migration 0010). Reads amounts and periods from enacted text, loads Treasury accounts, and links the two only through a reviewer who cites an official crosswalk. The link stops at the federal account and never reaches an award.
2. **Authenticated reviewers** (`fiscaliq/reviewers.py`, migration 0009). A reviewer is tied to a PostgreSQL login, and the database stamps it on each decision.
3. **Contested records can be settled** by an authenticated reviewer. The loader applies the choice.
4. **Speed** (`benchmark.py`, migration 0011). The planner repeated a full regrouping of awards for every action. The rewritten views return the same rows.
5. **Form 3X line 16** compared between two OpenFEC endpoints: 44 of 44 agree.

The rules, commands and measurements are in `BACKEND.md`.

## Your assignments

| Assignment | Status |
|---|---|
| Annual appropriation crosswalk | Built and tested on fictional text. Not run on a real law: `www.govinfo.gov` is blocked (HTTP 403 from the session's proxy), and so are `www.congress.gov`, `www.whitehouse.gov`, `tfx.treasury.gov` and `apportionment-public.max.gov`. |
| Line 16 against a filed report | Partly done. The raw e-filing data agrees, but `www.fec.gov` and `docquery.fec.gov` are blocked, so no filed form was opened. |
| Reviewer identity before any override | Done, in that order. |
| Large-data benchmark with refresh and re-review | Done. |

## Verification

- 175 Python tests passed on PostgreSQL 16.16, none skipped: the 144 from PR #6 and 31 new.
- Two existing assertions changed, because each lists every source or edge: `test_meta_names_the_dataset` now includes GovInfo, and `test_graph_and_evidence` now includes the appropriation edge. One browser selector was narrowed, because the page has a second table.
- A database seeded by PR #6's code upgraded in place. Totals, law lines, reconciliation rows and graph records were identical (813 rows).
- The TypeScript build and both browser checks passed.

## Please check

1. **The parser** (`_blocks`, `_terms`). It was written from knowledge of GovInfo's layout, not from a retrieved file. This is the largest risk here.
2. **The one-year default.** A paragraph with no stated period is treated as available for the act's fiscal year only. A general provision elsewhere in an act can say otherwise, and the parser would not see it.
3. **Accepted crosswalk hosts** in `check_appropriation_review`. The database checks the host and path, not whether the page states the account.
4. **Unenrolled reviewers** can still approve mappings and fund-code links, so your existing tests hold. Should production require a login for those too?
5. **`apply_review` now runs as the owner** (`SECURITY DEFINER`) with a fixed search path, because reviewers have no rights on `approved_mapping`.

## Not done

- No real appropriation link exists. The first needs one of the blocked sites, or files supplied by the owner.
- Rescissions, transfers and later amendments are not applied to enacted amounts.
- `/api/meta` is slower than before (2.0 to 2.9 seconds at 32,000 actions).
