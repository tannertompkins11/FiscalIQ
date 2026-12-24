# USAspending pilot · 24 December 2026

The command samples one calendar day of Department of Education prime contract actions in 2023–2025. Use Python 3.11+ and a new private directory outside the project. Keep all outputs and review records private.

```powershell
py -3 usaspending.py 2024-01-02 ../private_evidence
py -3 -m unittest -v
```

## Evidence and scope

1. [Transaction search](https://github.com/fedspendingtransparency/usaspending-api/blob/master/usaspending_api/api_contracts/contracts/v2/search/spending_by_transaction.md) filters awarding agency, date and contract codes A–D. Preserve the generated award ID. The search result's internal award identifier cannot distinguish actions.
2. Check the award detail endpoint for exact recipient UEI and a supported organizational category. A later change of recipient can block this check. No parent or subsidiary substitution is allowed.
3. Page through [award transactions](https://github.com/fedspendingtransparency/usaspending-api/blob/master/usaspending_api/api_contracts/contracts/v2/transactions.md). Require one matching contract action by date, modification and signed obligation within that award. Preserve its native transaction ID. Reject duplicate IDs, ambiguous matches and inconsistent pages.
4. Each candidate references zero-based entries in the pages array. They include the public URL, request body, UTC retrieval time and SHA-256 of the response bytes. Names, descriptions and raw responses are discarded. These hashes identify the observed payload but cannot reconstruct it. The field revision hash describes the normalized projection, independently of page ordering.

Requests are limited to five pages per query, 100 rows per page, four million bytes per response and 20 search hits per day. Failures abort before file creation. An empty successful search produces an empty candidate array. Existing files are never overwritten. This sample cannot establish complete coverage or annual totals. Paging over a changing source can omit rows.

## Review and loading boundary

The command writes unreviewed candidates only. For a trusted in-memory capture, pass independently verified Review objects to `Reviewed(sample, reviews).stage(year)`. A review requires exact UEI, organization ID, inclusive validity dates, positive evidence reference, named reviewer and explicit approval. Missing or overlapping matches block the batch. The caller must authenticate the reviewer, verify the evidence and check that the organization owns that UEI for the period. The adapter cannot authenticate a supplied string or detect alterations to a saved file.

Staging returns provenance and contract_action fields alongside the reviewer and review evidence reference. A future database loader must validate those references, reconcile conflicting revisions, insert provenance, and set contract_action.evidence to its returned primary key in one transaction. This command performs no database writes. `python -m fiscaliq ingest FILE` loads its output; reviews are then recorded in the database. See [backend guide](BACKEND.md).

## Validation

On 24 December 2026 a private live retrieval completed through all three endpoints. The empty review set blocked staging. No live records were approved or loaded. The ten baseline tests and ten additional offline tests passed. The synthetic suite covers pagination, deobligations, failed and empty requests, recipient checks, duplicate rejection and date-scoped approvals. The next step is independent review of the private sample and transactional PostgreSQL reconciliation.

Engineering attribution: GPT-6.3 Astra, medium reasoning, implemented this milestone; independent integration reran all 20 Python tests and syntax compilation. Frontend files and compiled bundle are unchanged from the tested Dec 23 baseline. Fresh frontend build was not available in this environment (npm package cache missing), and a fresh Chromium smoke test could not start (browser executable absent). This is a backend-only change.
