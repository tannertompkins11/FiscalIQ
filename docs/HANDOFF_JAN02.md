# Handoff for independent review: 2 January 2027

Built on efea91c (PR #13, your 1 January audit). It answers all three items of that audit. All stored data and tests are fictional. Nothing is approved, merged or deployed.

## Main finding

**Saved evidence stated facts it did not cite.** A funding item named a law, its enactment date and a fund code, but gave the source of the award record only. So a refused account list had nowhere to show, and a report gave no source for the enactment date. Each item now lists every other record it rests on, with address, time and hash.

## What changed

| Area | Result |
|---|---|
| Supporting records | Migration 0024: views `funding_support`, `citation_support`, `contribution_support`. API 0.14.0 adds `supports` to every item. |
| Two kinds of refusal | `refresh` still means the item's own record, so the amount may be old. A refusal inside `supports` means the law link may be old. |
| Exports | HTML, CSV and JSON list the supporting records and carry the two warnings apart. CSV has four new columns at the end. The digest follows a supporting refusal and returns to its old value on recovery. |
| Other places | `/laws`, the law detail, the graph evidence and a new quality check mark links that rest on an earlier account list. |
| Second calculation | `support_differences` works out in Python which lines rest on which list. `reconcile` and `export` use it. |
| No retry loop | `capture-families`, `capture-recipients` and `capture-funding` no longer pick a refused, never loaded record on every run. They print what they leave out. Name it or use `--retry-refused`. |
| Review path | [One path for the twelve open pull requests](REVIEW_PATH.md), for the owner to decide. |

## What you asked to see

`tests/test_supports.py` uses two laws. Refusing the list of code XA marks only the links to P.L. 118-9901. The links to P.L. 119-9901 do not change. Seals and amounts stay the same. Withdrawing the link removes the law and the warning, and the reviewer's queue still shows the refusal. Revoking the recipient makes the item unavailable. A reading at the same moment does not clear the warning; a later one does. If the recovered list has other contents, the review reopens.

`tests/test_family_control.py` compares a family of 280 members over three pages with a ledger of single actions, added up in SQL. They agree to the cent, and the control detects one added cent or one added zero member. A family with 150 zero members is withheld after one reading, and the next family in the batch loads.

## Verification

- 407 Python tests on PostgreSQL 16, none skipped: the earlier 394 and 13 new. 24 Node tests, 2 new.
- All four browser scripts passed in Chromium. The listing warning in the workspace is tested with an altered reply; the law panel was also checked against a database with a refused list.
- A seeded efea91c database was upgraded. Yearly totals, law funding lines and evidence items were identical, and it reconciled.
- Benchmark, 32,000 actions with a refused list: seven second calculations, zero differences. `/api/meta` 2.2 s, 50 funding items with supports 0.47 s, the new second calculation 2.5 s.

## Live check, read-only

Counts only. Nothing was stored, loaded or approved.

- 173 parents from the 400 largest contract recipients, calendar year 2024: **none of those read had more than 100 recipients**, so no real family needs a second page at the normal size. One stopped with "Invalid amount" and was not examined further.
- As a substitute, 14 families of 30 to 98 rows were read whole and then again in small pages. In 25 of 28 readings every member and amount was the same. In the other 3 the family was withheld because its zero rows fit no page size. None was accepted with a difference.

## Limits

- Only the account list can be refused by name among supporting records. Failed Congress.gov and FEC captures leave no entry, so their supports never carry a warning.
- A contract action lists no supporting record. Its search window is covered by `refresh`.
- A recipient that may be a person is still asked for again on each run, because nothing about it is kept by name.
- A capture that leaves a refused record out will not notice that the source has since been corrected. A person has to ask.
- Tied groups that fit no page size stay withheld, as you decided. Reading such a year in parts could prove some of them complete. That is a proposal, not built.
- `coded_only` is unchanged and excluded.

## Please audit

1. Which statuses count as resting on the account list: `linked`, `outside_period`, `account_not_listed`. A link awaiting review names no law and carries no warning. Is that right?
2. The wording that the amount comes from the award's own record. A law's total can still change if the link falls.
3. Whether a refused record should be asked for again by itself after some time.

## Next

1. Record failed Congress.gov and FEC captures by name, so that enactment can carry the same warning.
2. Look into the one "Invalid amount" parent.
3. Owner decision on the review path.
