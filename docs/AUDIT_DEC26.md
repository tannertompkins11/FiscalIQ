# Independent engineering audit · 26 December 2026

**Pass with limitations for synthetic review.** No production approval or publication. The delegated review was configured for GPT-6.3 Astra, medium reasoning. This records dispatch configuration only. The [source commit](https://github.com/tannertompkins11/FiscalIQ/commit/f62fe27ee02b0966f9ffb5ea494c8fb6b18916e2) credits Claude Opus 5.6. See the [original handoff](HANDOFF_DEC26.md).

## What the link establishes

The [USAspending download guide, p. 15](https://www.usaspending.gov/data/about-the-data-download.pdf#page=15) describes supplemental funding codes. The [account listing](https://github.com/fedspendingtransparency/usaspending-api/blob/master/usaspending_api/api_contracts/contracts/v2/disaster/federal_account/spending.md) and [award funding lines](https://github.com/fedspendingtransparency/usaspending-api/blob/master/usaspending_api/api_contracts/contracts/v2/awards/funding.md) provide different evidence. A unique code and a reviewed account can document an agency-reported association with an enacted law. The signed amount comes from award reporting. It cannot measure a section's appropriation, identify a particular contract action, or establish influence. Cumulative account amounts span recipients and periods. Do not add them to award amounts.

The reporting period ends on or after enactment and the fiscal year must reach the earliest known account opening year. A period containing enactment may include earlier days. This test cannot date an obligation within the period. An older award may receive later funding. Reporting can also include corrections after account expiration. Graph year filters use calendar dates, while the funding tables group by submission fiscal year.

## Findings and fixes

- A changed account listing retained approval. Even a removed account could recover its old approval once its original content returned. Migration 0008 pins all three source revisions and the latest accepted revision event. Earlier approvals remain in the log but need review again. The CLI now requires the event from the queue. SQL checks the pins at insertion and when displaying links. An unchanged recapture creates no new accepted event.
- An official host accepted unrelated pages and other laws. Approval now requires the matching law package and file in production. The dashboard uses the review citation. Neither URL matching nor the supplied locator verifies the text. The evidence API and Explorer expose the code definition, account listing and enactment separately, with dates and hashes. The payload hash covers the record's primary page. Supporting pages such as bill actions and additional listing pages remain in the capture. The projection revision covers the normalized record.
- Offsetting signed lines could match a missing award code total. SQL and the independent calculation now require an explicit matching value, including zero. A missing denominator tied in time with a valid observation also withholds the share until a strictly newer usable observation arrives.

## Reproduction and handoff

The input archive matched PR #5 tree `dd9e153dc7d258bd7e965e2954f8b3ae4bb79125`. All 17 changed blobs matched the new branch, including a byte-identical rebuild of app.js. The reconstructed source tree was `1d1b43aac827704297e2f0e6944b3928b58efc86`.

- The source passed 137 tests. All seven new methods failed on that version, five through failed assertions and two through missing interfaces. After the fixes 144 tests passed without skips on PostgreSQL 16.16, Python 3.12 and pandas 3.1.2. Two existing tests now require fresh review after a listing change and a law-specific citation.
- A seeded 0007 database upgraded twice with the second migration a no-op. All 31 organization, year and account totals were unchanged. Both legacy approvals reopened, withdrawing eight grouped law rows pending review. A fresh synthetic migration, seed and reconciliation passed.
- TypeScript and the offline and API-backed Chromium checks passed, including the three simulated supporting citations and a narrow viewport. The standalone demo omits database-only views.

Next, validate an explicit annual appropriation against enacted text and an official account crosswalk, preserving separate evidence for each page. Verify a filed Form 3X line 16 against the API and keep refunds separate. Authenticate reviewers before implementing any contested-record override. Recheck large graph workloads and the cost of reopening whole listings. The earlier private samples, refund-field comparison and large-volume timings were not independently reproduced. This audit used fictional fixtures exclusively.
