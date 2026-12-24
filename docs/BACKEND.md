# Backend: ingestion, reviews and API

## Run it

Needs PostgreSQL 14+ and Python 3.11+. The database role must be able to create the `btree_gist` extension (the database owner can).

```sh
pip install -r requirements.txt
createdb fiscaliq_demo
export FISCALIQ_DATABASE_URL=postgresql://localhost/fiscaliq_demo
python -m fiscaliq migrate --kind synthetic
python -m fiscaliq seed-synthetic
python -m fiscaliq serve        # http://127.0.0.1:8000, API docs at /docs
```

PowerShell uses `$env:FISCALIQ_DATABASE_URL = "..."`. Opening index.html directly still shows the offline fixture.

Tests: set `FISCALIQ_TEST_ADMIN_URL` to a role that may create databases, then run `python -m unittest -v`. Without it, database tests are skipped, so check the skip count. `browser_live.py` checks the running dashboard. Set `CHROMIUM_PATH` to use an installed browser.

## Real records

Use a separate database created with `migrate --kind production` and a private folder outside this repository.

```sh
python -m fiscaliq capture-lda "Client name" 2024 ../private_evidence
python -m fiscaliq capture-fec C00000000 2024 ../private_evidence
python -m fiscaliq capture-congress ../private_evidence 118-hr-1
python usaspending.py 2024-01-02 ../private_evidence
python -m fiscaliq ingest ../private_evidence/FILE.staging.json
python -m fiscaliq add-organization ID "Name" Technology --alias "Other name"
python -m fiscaliq propose
python -m fiscaliq queue
python -m fiscaliq approve SCHEME IDENTIFIER ID --relation same_entity --from 2023-01-01 --reviewer "Full Name" --evidence-url https://... --rationale "..."
python -m fiscaliq reconcile
```

Keys are read from `LDA_API_KEY`, `FEC_API_KEY` and `CONGRESS_API_KEY`, and sent only as request headers. FEC and Congress.gov require a free api.data.gov key. LDA works without one at a lower rate.

The API will not start on a production database unless `FISCALIQ_ALLOW_PRODUCTION=owner-approved` is set. That is the owner's decision under the [publication gate](PUBLICATION_GATE.md).

## Decisions

**Source records and mappings are stored apart.** Baseline fact tables required an organization ID during loading. They are now views of the same name over source tables joined to approved mappings. Approving or revoking a mapping changes every total at once, and an unapproved record cannot be counted. `sql/queries.sql` runs unchanged.

**A database is synthetic or production for life.** The kind is set at creation. A trigger accepts only `example.invalid` URLs in a synthetic database and only official hosts in a production one.

**Loading is all or nothing.** Each capture is one transaction, serialized per source. Every observed revision stays in `provenance` with its projection and payload hash. `revision_event` records what was accepted. An older capture loaded late is kept as history but does not replace newer data. FEC publishes one committee profile per two-year cycle, so the later cycle wins in any load order. Failed runs leave a run record and nothing else.

**Reviews are an append-only log.** Database constraints block two owners for one recipient or lobbying client at the same time. A PAC may be connected to several organizations, and cross-organization totals count it once. Name proposals carry a similarity score, which is not a probability.

**Two calculations must agree.** `reconcile` rebuilds the annual totals in pandas from source tables, without the SQL views. Export stops if they differ.

## Measurement rules

| Source | Rule |
|---|---|
| LDA | The latest amendment replaces earlier reports for the same registrant, client and quarter. Several originals with no later amendment are ambiguous and excluded. In-house expenses and outside-firm income are never added, because in-house totals can include payments to firms. |
| FEC | Form 3X line 23 only. Counts transactions from the current version of each report, excluding memo entries. Migration 0004 excludes a whole report when signed, non-memo transactions retained by the connector differ from its stated total. A missing total now rejects capture. |
| Congress.gov | `law_number` is set only for enacted bills. A bill citation in a filing is documented when the Congress follows the number, and inferred otherwise. |
| USAspending | Signed actions by action date, from the existing pilot capture. |

Lobbyist names, filing descriptions, payee names and individual payees are dropped before anything is written.

## Reporting safeguards

- The SQL reporting views and the independent pandas check both apply the report-level reconciliation rule. A report can be excluded even when a discrepancy reflects a legitimate omission from our narrow scope. Check the unreconciled report count before using any subtotal. Earlier captures may have treated missing reported amounts as zero. Recapture them before approval.
- The pandas comparison uses integer cents, including amounts beyond signed 64-bit range. A negative cent and an absent record are distinct.
- A graph edge is partly assumed if any contributing citation depends on an inference. The API retains each record's basis and the number inferred. The evidence response withholds reviewer names. Reviewer identities remain in the private audit log. Keep names out of free-text rationales and evidence URLs too.
- Ingestion failures store the exception class only. Detailed errors can contain source values and should stay in a private session.

## Limits

- Live checks so far are small. See the results below. No live record is approved, published or stored in this repository.
- Filings rarely state the Congress next to a bill number, so most real bill links will be marked as inferred.
- Matching Form 3X line 23 does not establish net giving after refunds, voids or corrections reported elsewhere. Review amended and voided transactions before treating figures as complete. A later retrieval can still contain an older source version. Retrieval order is an observation time, not a source version.
- Records deleted at the source are not detected. A capture proves what was seen, not what is missing.
- The reviewer check blocks obvious automation names and the CLI needs an interactive terminal. Neither authenticates a person.
- A bill's provenance hash covers its main page. The committee page hash stays in the capture file.
- USAspending capture still covers one agency day at a time. Program funding has no source yet, so no path links a bill to an award.
- The API has no authentication and binds to this machine only.

## Live check, 24 December 2026

The initial connector run was reported privately across all four sources. The later reconciliation audit used fictional records only. Every entity stayed unmapped, so every production total stayed empty.

| Source | Result |
|---|---|
| LDA | 19 reports for one client name loaded; 3 registrations excluded. The citation parser found 58 citations in 470 filing descriptions, none with the Congress stated. A separate pattern search found no missed or extra House or Senate bill numbers. |
| LDA terminations | 11 of 11 sampled termination reports had no other original for that quarter, so the ambiguity rule did not exclude them. The sample is too small to generalize. |
| FEC | One PAC, 2023-2025: 582 contributions in 36 reports. All 36 match the total stated on the report exactly. No superseded report or memo entry appeared, so those paths are tested only with fictional data. |
| Congress.gov | 5 bills loaded, with enacted and unenacted bills told apart correctly. |
| USAspending | 2 candidates from the existing one-day capture. |

Loading the same files again changed nothing. The first FEC run exposed committee profiles switching between cycles, which is now fixed and covered by a test.
