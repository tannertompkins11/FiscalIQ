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

Tests: set `FISCALIQ_TEST_ADMIN_URL` to a role that may create databases, then run `python -m unittest -v`. Without it, database tests are skipped, so check the skip count. `npm run test:cases` tests the case logic. `browser_live.py` and `browser_cases.py` check the running dashboard. Set `CHROMIUM_PATH` to use an installed browser.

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
python -m fiscaliq capture-awards UEI 2024-01-01 2024-03-31 ../private_evidence   # after approval
python -m fiscaliq capture-recipients ../private_evidence                          # names and stated parents of loaded recipients
python -m fiscaliq capture-families ../private_evidence                            # yearly totals of approved recipients and those under them
python -m fiscaliq capture-funding ../private_evidence                             # approved awards without funding
python -m fiscaliq capture-fund-codes ../private_evidence                          # codes on approved awards, and their accounts
python -m fiscaliq capture-laws ../private_evidence                                # enactment of laws named by those codes or by cited bills
python -m fiscaliq capture-related ../private_evidence                             # bills related to cited bills that did not become law
python -m fiscaliq refreshes                                                       # records whose newest reading was refused
python -m fiscaliq law-queue
python -m fiscaliq approve-law CODE LAW ACCOUNT --source-event EVENT --locator "Section and page" --reviewer "Full Name" --evidence-url URL --rationale "Evidence for this association"
python -m fiscaliq capture-treasury-accounts ../private_evidence                   # Treasury accounts behind approved awards
python -m fiscaliq capture-law-text ../private_evidence 118-42                     # appropriation paragraphs, from GovInfo
python -m fiscaliq appropriation-queue                                             # add --account 021-2020 for titles that differ
python -m fiscaliq approve-appropriation LAW KEY TREASURY_ACCOUNT --source-event EVENT --crosswalk-url URL --crosswalk-locator "Page" --reviewer "Full Name" --rationale "..."
python -m fiscaliq reconcile
```

Awards with more than 10 funding pages, or recipient windows that are too large, need several sessions:

```sh
python -m fiscaliq capture-funding ../private_evidence AWARD_ID --resumable --budget 60   # exit code 3 means paused; run it again to go on
```

`--budget` is the number of new requests in one session. `--restart` sets an old journal aside and begins again. `capture-awards` takes the same options.

Run `propose` after loading recipients or families. The queue then lists units under an approved parent first. `capture-families` accepts named UEIs only if they are approved or are a stated parent of an approved recipient.

`capture-laws` must also have loaded the enactment of any law used in the appropriation queue.

### Upgrading a production database made before 27 December

Migration 0013 stops counting every mapping and fund-code approval that has no authenticated reviewer. **Totals will drop, possibly to nothing, until those approvals are repeated.** The audit log is unchanged.

```sh
python -m fiscaliq migrate
python -m fiscaliq enroll-reviewer "Full Name" their_login
python -m fiscaliq quarantine        # each approval to repeat, with its organization and dates
```

The reviewer then checks the evidence again and runs `approve` or `approve-law` from their own login. Rejecting the pair or revoking the old approval also clears the entry.

### Reviewers with their own login

All new mapping, fund-code, appropriation and contested-record decisions need an authenticated reviewer in a production database. Create an ordinary PostgreSQL login with a password or other real authentication, then enroll it as the database owner:

```sh
python -m fiscaliq enroll-reviewer "Full Name" their_login    # repeat after each upgrade to refresh rights
```

The reviewer then connects with that login in `FISCALIQ_DATABASE_URL`:

```sh
python -m fiscaliq contested
python -m fiscaliq resolve-contested TYPE ID --keep REVISION --seen REVISION --seen REVISION --reviewer "Full Name" --evidence-url https://... --rationale "..."
```

If the reviewer chose content other than the one in use, the operator runs `python -m fiscaliq apply-resolutions`. The record stays out of totals until then.

For `approve-law`, copy the code, law, account and final event number from the same `law-queue` row. Check the actual text and supply the matching GovInfo public law PDF or HTML package URL or the Congress.gov public law PDF. An optional PDF page fragment such as `#page=3` is accepted. If the source changes, check the new queue and repeat the review. Legacy approvals from migration 0007 need fresh review. See [the audit](AUDIT_DEC26.md).

Keys are read from `LDA_API_KEY`, `FEC_API_KEY` and `CONGRESS_API_KEY`, and sent only as request headers. FEC and Congress.gov require a free api.data.gov key. LDA works without one at a lower rate.

The API will not start on a production database unless `FISCALIQ_ALLOW_PRODUCTION=owner-approved` is set. That is the owner's decision under the [publication gate](PUBLICATION_GATE.md).

## Decisions

**Source records and mappings are stored apart.** Baseline fact tables required an organization ID during loading. They are now views of the same name over source tables joined to approved mappings. Approving or revoking a mapping changes every total at once, and an unapproved record cannot be counted. `sql/queries.sql` runs unchanged.

**A database is synthetic or production for life.** The kind is set at creation. A trigger accepts only `example.invalid` URLs in a synthetic database and only official hosts in a production one.

**Loading is all or nothing.** Each capture is one transaction, serialized per source. Every observed revision stays in `provenance` with its projection and payload hash. `revision_event` records what was accepted. Order comes from the source's own version where it publishes one (Congress.gov update time, FEC amendment chains), and from retrieval time otherwise. `revision_event.basis` records which. An older version is kept as history but does not replace newer data, even if it was retrieved later. If two different contents cannot be ordered, the record is contested and leaves every total until newer evidence settles it. FEC publishes one committee profile per two-year cycle, so the later cycle wins in any load order. Failed runs leave a run record and nothing else.

**Reviews are an append-only log.** Database constraints block two owners for one recipient or lobbying client at the same time. A PAC may be connected to several organizations, and cross-organization totals count it once. Name proposals carry a similarity score, which is not a probability.

**A law is linked only through an official fund code.** Agencies tag some money with a Disaster Emergency Fund Code, and USAspending publishes the public law each code stands for. A link needs all of the following:

- the code names exactly one law, and Congress.gov confirms its enactment
- the account is listed under that code
- the award's lines match its stated total for the code
- the reporting period is not before enactment or before the account opened
- a person has reviewed the enacted text and recorded the section

Anything else is held, with its reason shown. Titles are never matched. Approval is tied to the code definition, account listing and enactment revisions. A change to any of them reopens the review, even when a prior version returns. The account listing covers the whole code, so a change elsewhere in that listing also triggers review.

**An annual appropriation is linked by a person, not by a match.** The enacted text states an amount and a period but no account. USAspending states each Treasury account and its period but no law. The database allows a link only when the two periods are identical, the law's enactment is confirmed and the paragraph has one clear amount. The reviewer must then cite an official budget or Treasury source that states the account. A matching title only decides what the queue shows first. The edge is marked reviewed, not documented. Awards name a federal account but never a Treasury account, so no award is linked to an annual appropriation and no share is calculated.

**Unclear paragraphs are held.** Several amounts, a portion with its own period, advance appropriations, obligation limits and a missing fiscal year each hold the paragraph with a reason and no amount. If no period is stated, the money is treated as available for the act's own fiscal year only.

**Search membership is inferred evidence.** A profile can list undated parents. A calendar-year search records which recipients came back for a specific identifier. The graph keeps the legacy edge key `stated_parent` but labels it inferred, with no dollar value. Both endpoints need full-year approval, each for a single organization. Cross-organization matches can still be investigated. They never move amounts between organizations or establish ownership.

**A recipient's year is checked against the source's own total.** `recipient_year_check` compares the loaded actions with the total USAspending states for the same recipient and year through another endpoint. The comparison runs only when the whole year was captured and approved. A difference is flagged and does not change a total, because the source can change between two captures. A populated search missing the searched recipient provides no comparable total. Only an empty search with a zero control total supplies zero by absence.

**Recipient API change** (0.9.0). Family results require full-year approval of the search identifier. Only the counted group shows money. Other groups retain counts and return null for obligation. Family totals and unidentified amounts are omitted to prevent reconstruction by subtraction. `has_unidentified` means a nonzero unidentified balance. Partial-year approvals still show loaded actions within approved dates, but the annual source amount and difference are null. A difference is also null for incomplete windows.

**Reviewer identity is the database login.** PostgreSQL authenticates the login, and a trigger stamps it on each decision. Nobody else can use an enrolled name, and an enrolled login cannot sign for another person. Reviewers can add decisions and read. They cannot load records. Owner and administrator logins cannot be enrolled. Migration 0012 rejects new unenrolled decisions. Migration 0013 removes older unauthenticated approvals from every production total. `quarantined_reviews` in `/api/meta` counts those still waiting. Enrolling a person later does not validate what was recorded under their name before.

**A cited bill meets award money only through the enacted law.** `/api/organizations/{id}/chains` joins three things already held to their own rules: a usable lobbying report that cites a bill, Congress.gov's record of that bill becoming law, and award obligations with a reviewed fund-code link to the same law. Reports and money are counted apart and then matched by law, so neither multiplies the other. Every cited bill is counted by outcome, including those that lead nowhere. Reports cover a quarter, so one from the quarter of enactment is placed neither before nor after it. Annual appropriations appear beside the chain and are never attributed to an award.

**Every quarterly law total opens into the lines behind it.** `/api/organizations/{id}/chains/{law}/lines?quarter=2024-04-01` pages through the award funding lines, each with its award, account, reviewed law text, source and running total. The last running total equals the quarter. The response carries a `version`. Send it with the next page, and if any line changed in between, the answer is 409 instead of pages that do not add up. `show=held` lists the lines left out, with one reason each: withdrawn award, unreconciled award, contested source, unreviewed link and so on. A code that names several laws puts its line under each, so never add held amounts across laws.

**A net line says what is inside it, or that this is unknown.** The connector adds source rows that agree on everything but the amount. It also stores how many rows went in and the sum of the negative ones, so a reversal is not hidden by netting. Older captures lack this. Since migration 0018 they read "Not recorded" everywhere, and a total that includes one has null increases and reductions, with the recorded part beside it. The record model and a database constraint both reject metadata that cannot fit the net amount: one value without the other, one row that is both an increase and a reduction, or reductions that would need negative increases. Migration 0017 stops an upgrade if a stored value breaks this. Correct it from evidence first.

**Every line names the responses it was added up from.** `source_page` holds each response's address, request body, retrieval time and hash. `funding_line_source` holds, for each accepted revision and line, the page, the row positions on it, and their net and reductions. The loader refuses a capture whose parts do not add up to the line, or that uses one row twice. `reconcile` repeats that sum from the tables. Both tables are append-only. A repeat capture with the same amounts adds missing pages without a new revision.

**Funding rows are read in order of amount, because the source's pages can lose rows.** USAspending breaks ties in its sort order differently on each page. Read by date, one row could come twice and its neighbour never, and the total could still match while two accounts were wrong. In order of amount, the amount at every place is fixed, so only equal amounts can change places. A group of equal amounts that crosses a page boundary is read again with a page size that holds the whole group. If no page can hold it, the award is skipped and counted as `funding_rows_not_separable`.

**The source's own totals check every award.** `award_funding_control` holds two figures USAspending works out itself, over rows with and without a fund code: the award's total and the total per federal account. They are read after the rows. An award whose lines differ from them in any account is held (`control_differs`). So is one read over several pages without a usable control (`control_missing`), which includes every multi-page award loaded before migration 0021 until it is captured again. These rules only take awards out. None admits an award that was held before. `/api/organizations/{id}/funding` counts the held awards by reason in `coverage.held`, without amounts (API 0.10.0).

**Contract search, award histories and recipient families are read the same way.** `paging.py` holds the one reader for lists with ties.
- *Contract search* is read by amount, no longer by date. The rows must equal the source's own count for the same search (`spending_by_transaction_count`). Before, an award whose only row was lost could go unnoticed if the repeated row belonged to a related recipient. Zero-dollar changes are common, so if a group of equal amounts fits no page, the dates are halved and each half is read. Each row has one date, so nothing is counted twice.
- *Award histories* are sorted by date. A date that crosses a page is read again on a page that holds it.
- *Recipient families* are sorted by amount, and many recipients tie at zero, where a loss changes no total. A listing is accepted if every tied group was read whole, or if every row has an identifier and none repeats. A listing of several pages is read twice and must be the same both times.
- *Accounts under a fund code* are sorted by a unique identifier, so there are no ties. The identifiers must rise, every page but the last must be full, and the accounts must add up to the stated totals.

Identical rows are never removed. Where a loss cannot be ruled out, the record is withheld.

**A refused refresh is kept beside the last valid record.** If the source's answer fails a completeness check, the capture lists the record under `withheld` with a reason, and the other records in the batch go on. A list that moved while it was being read still stops the capture, because a retry is the answer. The loader stores the refusal in `withheld_refresh` with its source page. It changes no record and no total. `refresh_standing` lists records whose newest reading was refused: `earlier_snapshot` if an older valid one is still shown, `never_loaded` if there is none. A later complete reading clears the entry. The time of reading decides, not the order of loading, and a tie does not clear it. For contract windows, a later listing that covers all the dates also counts. `law-queue` and `queue` say which evidence is from an earlier reading. `/api/organizations/{id}/refreshes` gives the same for approved records, without amounts (API 0.12.0). A recipient that may be a person leaves only a count, unless a record of it is already in use.

**An item cites every record it rests on.** A funding line can name a law, which its award record does not state. `supports` lists the other records with their role: the separate award totals, the meaning of the fund code, the accounts under it, the enactment. Citations list the bills compared, contributions the report that admits them. They stay outside the seal, because the facts taken from them are already in it. A refused account list marks only the lines whose link it decides, apart from `refresh`, which covers the item's own record (API 0.14.0). If no list was ever accepted for a code, the support has no source and says so.

**A refused record is not asked for again by default.** When nothing is named, captures leave out records that were refused and never loaded, and print them. Before, the same request was repeated on every run, and enough of them would have filled the list. `--retry-refused` or naming the record asks again.

**What the award page's total covers is now recorded, and the rule on it is unchanged.** `award_funding_scope` compares rows with a code to the total on the award page, and rows without one to the source's total for all rows less that figure. `coded_only` means both parts match, yet the award is still held because its lines exceed the total on its page. Whether to admit such awards is a decision for review.

**A capture too large for one session is replayed, not patched.** `--resumable` saves each accepted response in a private journal, cut down to the fields the connector uses. The next session runs the whole connector again from the start over the saved responses, so every check covers old and new pages alike. Entries are hash-chained, so an edited or reordered journal is refused; a half-written last line is dropped. On resuming, the last saved response is fetched again and must be the same. At the end, so must every saved response, middle pages included. Each was first read before the last one was saved and is read again after it, so if nothing differs they all held at one moment, unless a change was undone in between. This doubles the requests. They count against the budget and are saved as they pass. Any difference stops the capture. An unfinished journal cannot be loaded. Limits are 500 pages, 2,000 awards and 1,000 account-years.

**Cases stay in the browser.** The API remains read-only and learns nothing about an investigation. A case holds references, notes and a seal: a hash of the facts shown when the item was saved. Opening a case asks `/api/items` for the present state of each reference. Same seal means unchanged. A different one shows what changed. A record that left the approved set is "unavailable" and its content is withheld. Reports are made only after a fresh check of every item, and not at all if that check fails. An imported case file supplies references, notes and seals. Its facts are ignored and read again.

**Unlike amounts are never combined.** The comparison states shared awards, laws, bills, accounts and organizations. It subtracts only two amounts of the same measure. Case sums are per measure and cover saved items only. Reports put doubtful matches in their own section and carry the dataset banner.

**Reads use one snapshot.** Read-only connections run at REPEATABLE READ. Before, a load committing between two statements of one request, or of `reconcile`, could make a detail disagree with its total.

**Doubtful bill matches are apart by default.** `citations=supported`, the API default, counts reports that name the Congress and those whose assumed Congress nothing contradicts. `stated` keeps only the first group, `doubtful` only the doubtful, `all` everything. The panel starts with `stated`. Every answer lists doubtful matches separately, without money. The evidence graph leaves them out too unless `doubtful=true`, and says how many connections that affects. An assumption is doubtful if a loaded bill with the same number in another Congress already existed that quarter, or if the assumed bill had not been introduced by its end. Only loaded bills can be compared.

**A related bill never stands in for a cited one.** Congress.gov lists related bills and who identified each relationship. Laws made from a related bill appear in their own table, outside every count and without money. Only the Congressional Research Service label "Contained in public law" is described as the law containing the bill's text. The list comes from the cited bill's own page, because the label is worded differently from the other side.

**A contested record can be settled, for that moment only.** One decision covers every competing content at one point in the source's order. A third content, or a later sighting, reopens or replaces it.

**Two calculations must agree.** `reconcile` rebuilds the annual totals in pandas from source tables, without the SQL views. Export stops if they differ. Account funding, law links, appropriation links and law citations each have their own second calculation. The approvals behind all of them are now read from the review log rather than from `approved_mapping`, so a row added there by hand fails the check.

## Measurement rules

| Source | Rule |
|---|---|
| LDA | The latest amendment replaces earlier reports for the same registrant, client and quarter. Several originals with no later amendment are ambiguous and excluded. In-house expenses and outside-firm income are never added, because in-house totals can include payments to firms. |
| FEC | Form 3X line 23 only. Counts transactions from the current version of each report, excluding memo entries. Two current reports covering the same day are both excluded. Refunds (line 16) are shown beside the total and never subtracted, because the report does not say which contribution was returned. Migration 0004 excludes a whole report when signed, non-memo transactions retained by the connector differ from its stated total. A missing total now rejects capture. |
| Congress.gov | `law_number` is set only for enacted bills. A bill citation in a filing is documented when the Congress follows the number, and inferred otherwise. |
| USAspending actions | Signed actions by action date. A recipient window lists every action for one exact UEI over at most 92 days, and search rows must equal the award histories. An action missing from a later window is excluded as withdrawn. |
| Recipient families | Contract obligations of one calendar year for actions that match one identifier as recipient or parent. Rows must add up to the total from a second endpoint, within one cent per row, because the source rounds. Families can overlap and are never added. |
| Fund codes | Obligations per award, account and law, by fiscal period. Account totals under a code are cumulative since enactment, so they have no fiscal year and are never shown under one. |
| Enacted amounts | The amount one paragraph provides to a whole account. Never added to, or divided by, obligations. |
| Related bills | Congress.gov often states a higher count than it lists. Both numbers are stored, and `related_lists_short` counts the gaps. A missing relation proves nothing. |
| Treasury accounts | Yearly resources are shown beside the enacted amount for comparison. They can include earlier balances and transfers. |
| USAspending funding | Account obligations per award, summed by account, program activity and fiscal period. Lines must equal the account total stated on the award. Rows have no identifier and real rows can be identical, so they are added and never deduplicated. Outlays are discarded because they are running totals. |

Lobbyist names, filing descriptions, payee names and individual payees are dropped before anything is written.

## Reporting safeguards

- The SQL reporting views and the independent pandas check both apply the report-level reconciliation rule. A report can be excluded even when a discrepancy reflects a legitimate omission from our narrow scope. Check the unreconciled report count before using any subtotal. Earlier captures may have treated missing reported amounts as zero. Recapture them before approval.
- The pandas comparison uses integer cents, including amounts beyond signed 64-bit range. A negative cent and an absent record are distinct.
- A graph edge is partly assumed if any contributing citation depends on an inference. The API retains each record's basis and the number inferred. The evidence response withholds reviewer names. Reviewer identities remain in the private audit log. Keep names out of free-text rationales and evidence URLs too.
- Ingestion failures store the exception class only. Detailed errors can contain source values and should stay in a private session.

## Limits

- Live checks so far are small. See the results below. No live record is approved, published or stored in this repository.
- A cited bill counts as enacted only under its own number. Text often becomes law through a companion or a larger bill, so "not enacted" does not mean the proposal failed. Never read a missing chain as "no connection", or a present one as evidence of influence.
- Filings rarely state the Congress next to a bill number, so most real bill links will be marked as inferred.
- Matching Form 3X line 23 does not establish net giving after refunds, voids or corrections reported elsewhere. Review amended and voided transactions before treating figures as complete. A later retrieval can still contain an older source version. Retrieval order is an observation time, not a source version.
- Deletions are detected only for contract actions inside a recipient window. Contract actions have no version at the source, so retrieval time still orders them.
- An award's own hash covers its detail page. Its funding pages are stored beside it since migration 0018. Awards loaded earlier need a new capture to gain them, and `lines_without_pages` counts those.
- USAspending funding rows have no identifier. The separate totals would not show two offsetting edits within one account while a single-session capture is reading. A resumable capture rereads every page and would.
- Some groups of equal values fit no page size, even groups smaller than a page. Those families, awards and single days are withheld. So is an award with more than about 100 actions on one date.
- The count that checks a contract search is read after it. A row added in between withholds the window until it is captured again.
- Two accounts that swap places in a fund-code listing between two pages, with equal amounts, would not be seen.
- Drift in funding rows still stops the whole capture. It leaves no entry in `withheld_refresh`, because no file is written.
- Failed Congress.gov and FEC captures leave no entry by name, so only USAspending records can be marked as an earlier reading.
- The control totals name accounts, not program activities, periods or codes. Those rest on the reading order. Totals per code are checked against the award page where a law is linked.
- `award_funding_control` keeps the address and hash of the response with the award's total. The response with the account totals is recorded only in the private staging file.
- The account total stated on an award covers only rows with a fund code, on every award checked so far. Large, old awards also have rows without one, so they load but stay excluded as unreconciled. `funding_total_scope` counts awards where this explains the whole difference. The rule was not relaxed.
- An award whose recipient does not state that it is an organization is skipped and counted, not loaded. The default `capture-funding` list picks the first 50 awards without funding, so 50 or more such awards would block it. Name awards to go past them.
- A bill written as "S 2226", without a period, is not recognized in a lobbying report. New captures count these as `possible_bill_number_not_read`; the count can include text that is not a bill.
- That a family search matches the parent recorded on each action is inferred from its results: the members change by year. The source does not document it, and its rows do not repeat the parent.
- A stated parent can be wrong or out of date. In a live check, units were listed under a company with a different name from their present parent.
- A recipient that may be a person, or states no organization category, gets no profile. This includes parents that appear only as parents. New captures discard incidental parent and family names. Identifiers remain private evidence. Reassess legacy captures separately before any public use.
- The journal's lock on Windows uses a different system call and has not been run there.
- Cases exist in one browser profile and are not encrypted. Clearing site data deletes them. Two tabs editing at once: the last save wins. Anyone can edit a downloaded report; its digest shows only whether two reports hold the same evidence and notes.
- The reviewer check blocks obvious automation names and the CLI needs an interactive terminal. Neither authenticates a person. Only an enrolled login does.
- Reviewer logins protect against mistakes and impersonation, not against the database owner, who can change anything.
- A bill's provenance hash covers its main page. The committee page hash stays in the capture file.
- Fund codes cover emergency, disaster, wildfire and infrastructure money. Ordinary annual appropriations carry no code that names a law, so most awards have no law link. A reviewed appropriation reaches the account, never the award. Never read a missing link as "no law".
- For fund-code links the reviewer supplies the section of the law.
- The appropriation parser has only read fictional text written in GovInfo's layout, because govinfo.gov could not be reached. Check its first real output against the PDF, paragraph by paragraph.
- Paragraphs outside a recognized account heading, including general provisions, are counted and not loaded. Rescissions and later amendments to an act are not applied.
- Budgetary resources include balances carried forward and are not labeled budget authority. The baseline `program_funding` table stays empty.
- Account data is reported per award. It never identifies a contract action. Fiscal-year funding and calendar-year obligations describe the same commitments, so never add them.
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

## Live check, 25 December 2026

Private captures, loaded into a disposable production-kind database. No mapping was approved and no record or identifier is in this repository.

| Check | Result |
|---|---|
| FEC lineage | One PAC, 2023-2024: 29 report versions, 24 current, 5 superseded, with one chain of three versions. All 24 current reports match their itemized contributions exactly, including reports with negative (voided) entries. Line 16 refunds appear on several reports. |
| Recipient windows | Two UEIs, one month each. Search and award histories agreed for every award. Reloading changed nothing. |
| Account funding | 7 of 8 awards match the stated account total. For the eighth, the source's own lines and stated total disagree, so it is excluded. |
| Congress.gov | Both bills carried an update time. |

A busy recipient needs about two requests per award. One month for one recipient took 105 requests and nearly four minutes.

## Live check, 26 December 2026

Private captures, loaded into a disposable production-kind database. No mapping or law link was approved.

| Check | Result |
|---|---|
| Fund-code list | 52 codes. 48 name one law, one names four, and three name none. |
| Account listings | Codes Z, AAJ and 1: 120, 44 and 17 accounts. Treasury accounts add up to the stated totals exactly. |
| Enactment | 5 of 5 laws returned a bill and one enactment date. |
| Awards | 18 sampled, 12 loaded, 6 refused because the recipient's organization status was unresolved. All 12 match their stated account total. All 37 lines carry a code, all match the award's own total per code, and no coded line predates its law or uses an unlisted account. |
| Refund field | In 15 of 15 reports with a nonzero value, the OpenFEC field equals the itemized Schedule A line 16 receipts in size. Filers enter those receipts with either sign, so the itemized sign is unreliable. |

The first request for a code's account listing can take over a minute at the source.

## Live check, 27 December 2026

| Check | Result |
|---|---|
| Form 3X line 16 | Raw e-filed reports and processed reports come from separate OpenFEC endpoints. In 44 of 44 reports with a nonzero value, each from a different committee, the two agree on line 16 and line 23 to the cent. The raw field has a different name, `fed_candidate_committee_contribution_refunds_period`. No filed form was opened, because fec.gov could not be reached. |
| Treasury accounts | 6 federal accounts, fiscal years 2023-2025: 99 Treasury accounts loaded, none refused. Reloading one file changed nothing. |
| Law text | Not retrieved. The network policy blocks govinfo.gov and www.congress.gov. |

## Live check, 28 December 2026

Private captures, loaded into a disposable production-kind database. No mapping was approved, so every total and chain stayed empty.

| Check | Result |
|---|---|
| Bill citations | 57 reports for one client name and year: 128 citations of 38 bills. None states its Congress, so all are marked as assumed. |
| Outcomes | Of the 12 most-cited bills, 2 were enacted. Congress.gov gave one enactment date for each, on the same bill number as the citation. 11 citations reach those two laws. |
| Law text and filed forms | Not retrieved. The network policy still blocks govinfo.gov, api.govinfo.gov, whitehouse.gov, treasury.gov and fec.gov. |

## Live check, 29 December 2026

Private captures, loaded into a disposable production-kind database. No mapping was approved, so every total and chain stayed empty.

| Check | Result |
|---|---|
| Related bills | 5 bills loaded. Congress.gov states 427 related bills and lists 415; 4 of the 5 lists are short. Reloading changed nothing. |
| Relationship labels | Eight combinations of label and source. "Contained in public law" appears on the page of the bill whose text was used. The law's page says "Public law contains the text" instead. |
| Account funding | 14 mid-sized awards tried, 11 loaded. Two were refused because the recipient's organization status was unresolved, and one ran out of time. 10 of 11 match their stated total. |
| Netted lines | 250 source rows became 128 lines. 37 lines combine several rows, and 14 of those had hidden a reduction. |
| Very large awards | 6 of the 8 largest awards tried exceed the connector's page budget and cannot be captured. The other two had unresolved recipients. |

## Live check of large awards, 29 December 2026

Private captures with `--resumable`. Nothing is approved, and neither the awards nor their amounts are recorded here.

| Check | Result |
|---|---|
| Resuming | One award was captured in 6 sessions of at most 12 new requests: 68 responses, 48 of them read again at the end. No response had changed. |
| Beyond the old limit | 22 funding pages against the earlier limit of 10. 2,182 source rows, of which 429 carry an obligation, became 242 lines. |
| Source pages | Every one of the 429 rows is tied to its page and position. 27 lines draw on more than one page. |
| Reversals | 28 lines had netted a reduction against other rows. |
| Loading | Loaded into a disposable production-kind database in 0.3 s. A second load changed nothing. Reconciliation passed. |
| Stated total | **Does not match.** The lines add up to about 0.5% more than the award page states. The gap lies in two of its four fund codes. The award is excluded from funding totals. |
| Identical rows | 14 groups of identical rows. Counting each group once would not close the gap either, and nothing in the source says whether they are repeats or separate entries. |
| A second large award | 908 rows. The page total equals only the 283 rows with a fund code. The other 625 are older, carry none and hold most of the money. |

## Live check of funding pages and controls, 31 December 2026

Private, read-only requests. Nothing was loaded or approved. Awards and amounts are not recorded here.

| Check | Result |
|---|---|
| Sample | 40 awards from five departments, picked by rank of size, not at random. 33 had funding rows, 10 of them more than one page. |
| Read by date, the old way | 3 of the 10 multi-page awards differed from the source's own total, by 0.1% to 4%. The row count was right, so some rows came twice and others never. The other 30 awards matched. |
| Seven sort orders | On 6 of the 10 awards, different orders returned different rows, with the same row count each time. |
| Read by amount | All 10 matched the source's total for every federal account and every fund code. |
| New connector | 26 awards captured, 10 of them multi-page. All 26 matched the control in every account. 4 more were refused because no award stated that the recipient is an organization. |
| Scope of the stated total | On all 26, rows with a fund code add up to it exactly. 11 also match in full. The other 15 have older rows without a code and stay held. |
| Resuming | One award that failed before was captured in 6 sessions: 22 responses, all 22 read again, no change. |

The mismatch of 0.5% found on 29 December fits this fault. That award was not captured again, so the cause is likely, not confirmed.

## Live check of contract search and other lists, 1 January 2027

Read-only. Nothing was stored in this repository, loaded or approved.

| Check | Result |
|---|---|
| Ties in contract search | One recipient and 15 days, 356 rows. Read by date at 70 rows a page, 3 rows came twice and 3 never came. At 100 rows a page nothing was lost, by luck. |
| The new reading | 356 of 356 rows at both page sizes, equal to the source's count. 42 rows were zero-dollar. |
| A small window end to end | 4 days, 46 requests, 22 actions. Search, count and histories agreed. |
| Another window | Refused: an award now names a different recipient. This older rule stops the whole capture. |
| Recipient families | Four recipients for 2024 agreed with their totals, each with a single row. A separate text search of 200 recipients over two pages was the same in both readings. |
| Fund-code accounts | Six codes with 17 to 205 accounts: identifiers unique and rising, totals equal to the cent. |
| Not completed | A 3-day window for a large recipient ran out of time. No multi-page family of a real parent was tested. |

**Coded and uncoded amounts.** The USAspending glossary says the fund code applies to obligations from disaster or emergency appropriations, and that `Q` is the default for all other funding. So a row without a code is one where none was reported, not ordinary funding. Neither the glossary nor the data dictionary defines which rows `total_account_obligation` covers. `coded_only` awards stay excluded.

## Live check of family pages, 2 January 2027

Read-only, calendar year 2024. Nothing was stored, loaded or approved.

| Check | Result |
|---|---|
| Size of real families | 173 parents from the 400 largest contract recipients. None of those read exceeded one page of 100. One stopped with "Invalid amount". |
| Small pages against a whole page | 14 families of 30 to 98 rows, read at 10 and 25 rows a page: 25 of 28 readings equal in every member and amount, 3 withheld because of tied zero rows, none wrong. |

## Live check of recipient families, 30 December 2026

Private captures, loaded into a disposable production-kind database. Nothing was approved, so every view stayed empty.

| Check | Result |
|---|---|
| Yearly totals | 5 recipients, calendar year 2024, four windows each: 68 actions. All 5 sums equal the total the source states through the other endpoint, to the cent. The sample is small recipients only. |
| Families | 6 searches of two parents, 2023-2025. All rows add up to the stated total; one differed by a cent of rounding. |
| Parents over time | One parent had 17, 39 and 9 recipients in the three years. Another, which is the present parent of the same company, had 0, 0 and 4. |
| List of children | The same 47 recipients for every year asked, with amounts of zero for 2023 and 2024. Not used. |
| Profiles | 5 loaded with 3 to 5 stated parents each. The sixth, only a parent, stated no category and was left out. |
| Loading | 44 recipients, all named. Loading everything again changed nothing. |

## Speed on a large fictional database

After migration 0021, on 31 December, with a control for each of the 4,000 awards: account funding 0.36 s (0.19 before, now with the reasons awards are held), `/api/meta` 1.82 s, graph at depth 3 0.58 s. Six second calculations gave zero differences.

After migration 0019, on 30 December, with 20 families of 200 for each of three years added: recipients and families 0.03 s, refreshing 4,374 proposals 1.80 s, `/api/meta` 1.75 s.

`python benchmark.py` creates and drops its own database: 32,000 actions, 4,000 awards, 400 accounts and 1,500 law paragraphs. Seconds, one run each on a 4-core container. Both columns were measured on 28 December.

| Step | Before migration 0014 | After |
|---|---|---|
| `/api/meta` | 2.62 | 1.10 |
| Graph, depth 3 | 1.05 | 0.55 |
| Graph from a law | 0.86 | 0.87 |
| Law queue, first and second refresh | 0.35, 0.33 | 0.38, 0.34 |
| Appropriation queue, first and second refresh | 0.87, 0.41 | 0.78, 0.41 |
| Loading a refresh, USAspending and GovInfo | 0.34, 0.32 | 0.50, 0.58 |
| Cited bills to awards, list and one law | new | 0.19, 0.18 |

Three changes: the quality conditions compute each funding line's standing once instead of three times, connections turn off PostgreSQL's query compilation, and loads of 200 or more rows refresh the planner's statistics. Without the last one, `/api/meta` took 2.8 to 4.1 seconds straight after a refresh, so loads are slightly slower in exchange. The API limit is 10 seconds.

Migration 0015 requires authenticated decisions covering the entire old interval before an entry leaves the quarantine queue. A revoked replacement can reopen the gap. A rejection for a different organization cannot close the review.

The chain detail endpoint includes a timeline of active calendar quarters. The obligation is a signed decimal string or null for no reviewed link. The citation display limit never caps quarterly counts. The funding table includes the reviewed law text URL.

After migration 0018, on the same data, one run: `/api/meta` 1.05 s, one law in detail 0.29 s, lines behind a quarter 0.15 s, evidence search over 2,400 items 0.17 s, rechecking 50 saved items 0.05 s.

After migration 0016, measured on 29 December on the same data: `/api/meta` 1.06 s, one law in detail 0.40 s (0.18 before, now with left-out lines), and the lines behind one quarter 0.23 s. Every page request reads the whole quarter, to seal the version and carry the running total.

`python chain_demo.py` rebuilds the offline example from a freshly seeded fictional database.

### December 29 audit

Migration 0017 rejects splits that imply a negative increase or two signs in a single source row. An invalid historical row will block migration until corrected from evidence. For empty or partially documented sets, gross increases and reductions are null. A known net stays available, including zero. Award URLs identify the overview only. Migration 0018 adds the exact funding pages beside them.

The browser checks each line position and running balance in integer cents. Previous and next page navigation retain opening balances. The version token and the quarter amount must agree. A discrepancy stops the display. The preview uses the same code against bundled fictional data.
