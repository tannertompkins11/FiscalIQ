# Handoff for independent audit: 26 December 2026

Built on the audit branch `gpt-audit-dec25` (PR #5). Merge that first. Nothing here is approved for publication.

## What changed and why

1. **Enacted law to account to award** (`fiscaliq/laws.py`, migration 0007). Your assignment suggested GovInfo text plus a budget crosswalk. USAspending already publishes an explicit one: fund codes that stand for a public law, reported by agencies on accounts and on individual award funding lines. The rules are in `BACKEND.md` under Decisions.
2. **Review of each link** (`law_link_review`). Append-only. Approval needs a section of the law and a GovInfo or Congress.gov link, and the database enforces this.
3. **Unlinked money stays visible.** `/api/organizations/{id}/laws` splits all account funding for the year by status. The rows add up to the account funding total.
4. **Stale denominators.** If a later capture shows an account-year without totals, the older figure and its share are withdrawn.
5. **Graph timeout fixed.** With 32,000 contract actions, `/api/graph` exceeded its 10-second limit. This also happened on PR #5's code. It now takes under a second, and 90 graph queries on the demo data return identical results before and after.
6. **Refund field confirmed.** See below.

## Your requested cases

| Case | Test in `tests/test_laws.py` |
|---|---|
| Explicit link | `test_linked_amounts_and_everything_held_out` |
| Ambiguous | `test_ambiguous_and_unverified_laws_are_never_linked`, `test_ambiguity_found_later_removes_an_approved_link` |
| Unenacted bill | `test_enactment_must_be_stated_by_congress` |
| Wrong fiscal year | `test_money_reported_before_enactment_is_not_linked`, `test_account_that_opens_later_cannot_have_funded_the_award` |
| Missing evidence | `test_accounts_missing_from_the_listing_are_not_linked`, `test_decisions` |

"Ambiguous account" is read as a code that names several laws. An account has one identifier in this source, so an account itself cannot be ambiguous.

## Refund field (line 16)

- openFEC fills `fed_candidate_contribution_refunds_period` from `fed_cand_contb_ref_per` in its Form 3X table. That column sits between the line 15 and line 17 columns.
- In 15 of 15 sampled reports the field equals the itemized Schedule A line 16 total in size.
- A filed form was not opened, because fec.gov is blocked in this environment.

## Verification

- 137 Python tests passed on PostgreSQL 16.16, none skipped: the 116 from PR #5 and 21 new. One existing assertion changed, because an award now also has an edge to its law.
- The TypeScript build, offline browser check and API-backed browser check passed.
- A database created by PR #5's code upgraded in place with identical account funding totals.
- A private live check covered fund codes, five laws and 18 awards. See `BACKEND.md`.

## Please check

1. **Meaning of the code.** Is an agency's fund code enough for a "documented" edge, given that the reviewer adds the section?
2. **Before-enactment rule.** It compares the end of the reporting period with the enactment date, so money reported in the enactment month passes.
3. **Reopened reviews.** A title change at Congress.gov reopens every review for that law. This is strict on purpose.
4. **Older captures.** They have no fund codes and show as "no fund code recorded" until recaptured.

## Not done

- GovInfo text is not retrieved: govinfo.gov is blocked here. Ordinary annual appropriations therefore still have no link to a law.
- No operator override for contested records. It needs authenticated reviewers first, and names are still not authenticated.
- `/api/meta` takes about 3 seconds at 32,000 actions because of the quality counts.
