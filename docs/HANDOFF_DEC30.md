# Handoff for independent audit: 30 December 2026

Built on 164274f. There was no newer audit to respond to: your 29 December assignment was completed in the second sprint of that day. Nothing here is approved for publication. `main` is untouched.

## Why this work

Contract recipients had no names, so the review queue could propose nothing for them, and an organization's subsidiaries could be missing without any sign. Nothing outside our own captures checked a contract total either.

## Features

| Feature | Result |
|---|---|
| Recipient names and parents | `capture-recipients` loads the name, other reported names and every stated parent of a recipient. |
| Dated families | `capture-families` loads each recipient under an identifier for one calendar year, checked against a second endpoint. |
| Proposals | A unit under an approved parent is proposed even if its name differs. Competing organizations are listed. Nothing is approved. |
| Outside check | Each fully captured recipient-year is compared with the source's own total. |
| Interface | New Contract recipients panel, and dated parent lines in the graph. New `/api/organizations/{id}/recipients`; API 0.8.0. |
| Missed bill numbers | "S 2226" is still not read as a bill. New captures count such text. |

## Files

`fiscaliq/recipients.py` (new), `sql/migrations/0019_recipient_families.sql` (new), `tests/test_recipients.py` (new), `records.py`, `ingest.py`, `entities.py`, `reconcile.py`, `api.py`, `cli.py`, `lda.py`, `synthetic.py`, `live.tsx`, `explorer.tsx`, `browser_live.py`, `benchmark.py`.

## Verification

- 320 Python tests on PostgreSQL 16, none skipped: the earlier 297 and 23 new. The modules ran in parallel. 10 case-logic tests passed.
- One older expectation changed: the review queue in `test_database.py` now also holds the new fictional unit.
- Upgrade from 164274f: all 97 earlier tables and views kept their contents except `quality_check`. Reconciliation passed after the upgrade and on a fresh database.
- Offline, dashboard and workspace browser checks passed. The single-file preview was not rebuilt or checked.
- Live: 5 of 5 recipient-years match the source to the cent. Details are in `BACKEND.md`.

## Defects and limits

- The parent match in a family search is inferred from its results, not documented by the source.
- The live totals cover small recipients, one year. A large recipient was not compared.
- The source can change between the two captures, so a difference is flagged, not excluded.
- `/api/meta` took 1.75 s on the large database, against 1.05 s on 29 December. The benchmark now also holds 12,000 family rows, so the two runs are not like for like.
- `capture-recipients` and `capture-families` are not resumable. They stop at 40 recipients and 60 recipient-years.
- www.govinfo.gov is still blocked. www.fec.gov was not tried again.

## Please audit

1. **Standing rules** in `family_standing`: is `part_year` right for a recipient approved for only some days?
2. **What the panel discloses.** With one undecided unit, its yearly amount is visible without a name. Is that acceptable for production?
3. **The rounding allowance** of one cent per source row.
4. **`_entities` in `ingest.py`**: which record may name an entity, and whether a name can be lost or replaced wrongly.
5. **The person filter** in `recipients.py`: categories that should also be refused.

## Next

1. Still open from 29 December: the stated-total rule for large awards, and whether "S 2226" should count.
2. Compare a large recipient's full year, using resumable windows.
3. Get www.govinfo.gov and www.fec.gov allowed, then finish the law text and Form 3X checks.
4. Consolidate the open pull requests. `main` still holds the first prototype.
