"""Strict shapes for projected source records. Unknown or missing fields reject the whole batch."""
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
import json
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Money = Annotated[Decimal, Field(max_digits=18, decimal_places=2, allow_inf_nan=False)]
FundCode = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{1,3}$")]
LawId = Annotated[str, StringConstraints(pattern=r"^[0-9]{2,3}-[0-9]+$")]
Account = Annotated[str, StringConstraints(pattern=r"^[0-9]{3}-[0-9]{4}$")]
CommitteeId = Annotated[str, StringConstraints(pattern=r"^C[0-9]{8}$")]


class Projected(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AwardAction(Projected):
    transaction_id: Text
    award_id: Text
    recipient_uei: Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{12}$")]
    awarding_agency: Text
    action_date: date
    modification: Text
    obligation: Money


class WindowEntry(Projected):
    transaction_id: Text


class AwardWindow(Projected):
    """Everything the source listed for one exact recipient and date range, including nothing."""
    window_id: Text
    recipient_uei: Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{12}$")]
    start_date: date
    end_date: date
    net_obligation: Money
    transactions: list[WindowEntry]


def _fits(rows, net, reductions):
    if net - reductions < 0:
        raise ValueError("Reductions leave a negative gross increase")
    if rows == 1 and reductions != min(net, 0):
        raise ValueError("One row is either an increase or a reduction")


class LineSource(Projected):
    """The rows one response gave to one funding line, by their place on that page."""
    page: Annotated[int, Field(ge=0)]
    positions: Annotated[list[Annotated[int, Field(ge=1, le=100)]], Field(min_length=1)]
    obligation: Money
    reductions: Annotated[Money, Field(le=0)]

    @model_validator(mode="after")
    def fits(self):
        if len(set(self.positions)) != len(self.positions):
            raise ValueError("Repeated row")
        _fits(len(self.positions), self.obligation, self.reductions)
        return self


class FundingLine(Projected):
    federal_account: Annotated[str, StringConstraints(pattern=r"^[0-9]{3}-[0-9]{4}$")]
    account_title: Text
    program_activity_code: Text | None
    program_activity_name: Text | None
    fiscal_year: Annotated[int, Field(ge=2017, le=2035)]
    fiscal_period: Annotated[int, Field(ge=1, le=12)]
    obligation: Money
    fund_code: FundCode | None = None
    # How many source rows were added into this line, and the sum of the negative ones. Unknown in older captures.
    source_rows: Annotated[int, Field(ge=1)] | None = None
    source_reductions: Annotated[Money, Field(le=0)] | None = None

    @model_validator(mode="after")
    def reversals_fit(self):
        """Recorded reversals must fit the net amount. A half-recorded pair is not knowledge."""
        if (self.source_rows is None) != (self.source_reductions is None):
            raise ValueError("Row count and reductions go together")
        if self.source_rows is not None:
            _fits(self.source_rows, self.obligation, self.source_reductions)
        return self

    def key(self):
        """What makes two source rows part of one line: everything but the amount."""
        return (self.federal_account, self.account_title, self.program_activity_code or "", self.program_activity_name or "",
                self.fiscal_year, self.fiscal_period, self.fund_code or "")


class CodeTotal(Projected):
    fund_code: FundCode
    obligation: Money


class AwardFunding(Projected):
    """Federal account obligations an agency reported against one award. Never tied to one action."""
    award_id: Text
    recipient_uei: Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{12}$")]
    total_obligation: Money
    account_obligation: Money
    lines: list[FundingLine]
    fund_codes: list[CodeTotal] = []

    @model_validator(mode="after")
    def distinct_lines(self):
        if len({line.key() for line in self.lines}) != len(self.lines):
            raise ValueError("Repeated funding line")
        return self


class AccountTotal(Projected):
    federal_account: Account
    obligation: Money


class AwardFundingControl(Projected):
    """The source's own totals over an award's funding rows, with and without a fund code. Used only to check them."""
    award_id: Text
    obligation: Money
    accounts: list[AccountTotal]

    @model_validator(mode="after")
    def complete(self):
        if len({a.federal_account for a in self.accounts}) != len(self.accounts) or sum(a.obligation for a in self.accounts) != self.obligation:
            raise ValueError("Accounts do not add up to the award")
        return self


class FederalAccountYear(Projected):
    """Budgetary resources include balances carried forward, so they are not new budget authority."""
    account_year_id: Text
    federal_account: Annotated[str, StringConstraints(pattern=r"^[0-9]{3}-[0-9]{4}$")]
    fiscal_year: int
    title: Text
    agency: Text
    budgetary_resources: Money
    obligated: Money


class AccountYearGap(Projected):
    """The source listed this account-year but reported no usable totals for it."""
    account_year_id: Text
    federal_account: Account
    fiscal_year: int


class NamedLaw(Projected):
    law_id: LawId
    designation: Text
    title: Text
    text_url: Annotated[str, StringConstraints(pattern=r"^https://(www\.govinfo\.gov|example\.invalid)/")]


class FundCodeRecord(Projected):
    """An official code for designated money. It may name one law, several, or none."""
    fund_code: FundCode
    laws: list[NamedLaw]


class CodeAccount(Projected):
    treasury_account: Text
    federal_account: Account
    account_title: Text
    first_year: int | None
    last_year: int | None
    obligated: Money
    resources: Money


class FundCodeListing(Projected):
    """Every account reported under one code, cumulative over all years. It has no fiscal year."""
    fund_code: FundCode
    obligated: Money
    resources: Money
    accounts: list[CodeAccount]

    @model_validator(mode="after")
    def complete(self):
        if (sum(a.obligated for a in self.accounts), sum(a.resources for a in self.accounts)) != (self.obligated, self.resources):
            raise ValueError("Accounts do not add up to the stated total")
        return self


class EnactedLaw(Projected):
    law_id: LawId
    bill_id: Text
    title: Text
    enacted_on: date


class Provision(Projected):
    """One paragraph of an enacted law that appropriates money. `held` says why its terms are unclear."""
    provision_key: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]
    position: int
    division: Text | None
    title: Text | None
    agency: Text | None
    heading: Text
    statute_page: Annotated[str, StringConstraints(pattern=r"^[0-9]+ STAT\. [0-9]+$")]
    fiscal_year: int | None
    amount: Money | None
    first_year: int | None
    last_year: int | None
    no_year: bool
    held: Literal["fiscal_year_not_stated", "several_amounts", "several_periods", "advance", "limitation"] | None
    excerpt: Text


class LawText(Projected):
    law_id: LawId
    provisions: list[Provision]


class TreasuryAccount(Projected):
    """What an account symbol means. Its amounts change monthly and are kept in TreasuryAccountYear."""
    treasury_account: Text
    federal_account: Account
    title: Text
    agency: Text
    first_year: int | None
    last_year: int | None


class TreasuryAccountYear(Projected):
    account_year_id: Text
    treasury_account: Text
    fiscal_year: int
    budgetary_resources: Money
    obligated: Money


class Citation(Projected):
    bill_id: Text
    citation: Text
    congress_stated: bool


class LdaFiling(Projected):
    filing_uuid: Text
    registrant_id: Text
    client_id: Text
    client_name: Text
    filing_type: Text
    filing_year: int
    quarter: int
    amendment: bool
    posted_at: AwareDatetime
    amount_kind: Literal["in_house_expense", "outside_income", "not_reported"]
    amount: Money | None
    issues: list[Text]
    citations: list[Citation]


class FecCommittee(Projected):
    committee_id: CommitteeId
    name: Text
    cycle: int
    committee_type: Text
    designation: str | None
    organization_type: str | None
    connected_organization: str | None


class FecReport(Projected):
    report_id: Text
    committee_id: CommitteeId
    file_number: int
    report_type: Text
    report_year: int
    coverage_start: date
    coverage_end: date
    most_recent: bool
    contributions_reported: Money
    refunds_reported: Money | None = None
    amendment_chain: list[int] = []
    superseded_by: int | None = None


class FecDisbursement(Projected):
    sub_id: Text
    committee_id: CommitteeId
    recipient_committee_id: CommitteeId
    candidate_id: str | None
    file_number: int
    transaction_id: Text
    paid_on: date
    amount: Money
    memo: bool


class BillCommittee(Projected):
    system_code: Text
    name: Text
    chamber: Text


class Bill(Projected):
    bill_id: Text
    title: Text
    introduced: date
    policy_area: str | None
    law_number: str | None
    latest_action_on: date | None
    latest_action: str | None
    committees: list[BillCommittee]


class BillRelation(Projected):
    related_bill_id: Text
    relationship: Text
    identified_by: Text
    listed_law_id: LawId | None


class BillRelations(Projected):
    """Other bills the source relates to one bill. `stated_count` can exceed what the source lists."""
    bill_id: Text
    stated_count: Annotated[int, Field(ge=0)]
    relations: list[BillRelation]


Uei = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{12}$")]


class StatedParent(Projected):
    parent_uei: Uei
    parent_name: Text


class RecipientProfile(Projected):
    """Names and parents the source has ever reported for one recipient. None of them carries a date."""
    uei: Uei
    name: Text
    alternate_names: list[Text]
    parents: list[StatedParent]

    @model_validator(mode="after")
    def distinct(self):
        ueis = [p.parent_uei for p in self.parents]
        if len(set(ueis)) != len(ueis) or self.uei in ueis or len(set(self.alternate_names)) != len(self.alternate_names):
            raise ValueError("Repeated name or parent")
        return self


class FamilyMember(Projected):
    member_uei: Uei
    name: Text
    obligation: Money


class RecipientFamily(Projected):
    """Contract obligations in one calendar year, by recipient, for actions naming one recipient or parent."""
    family_id: Text
    searched_uei: Uei
    year: Annotated[int, Field(ge=2023, le=2025)]
    source_rows: Annotated[int, Field(ge=0)]
    stated_total: Money
    unidentified: Money
    members: list[FamilyMember]

    @model_validator(mode="after")
    def complete(self):
        if self.family_id != f"{self.searched_uei}:{self.year}" or len({m.member_uei for m in self.members}) != len(self.members):
            raise ValueError("Repeated or misnamed recipient")
        if self.source_rows < len(self.members) or not self.source_rows and self.unidentified:
            raise ValueError("More recipients than source rows")
        # The source rounds each sum, so a cent per row is allowed and no more.
        if abs(self.stated_total - self.unidentified - sum(m.obligation for m in self.members)) > Decimal("0.01") * max(self.source_rows, 1):
            raise ValueError("Recipients do not add up to the stated total")
        return self


# type: (source, model, table, key column, order within a batch)
TYPES = {
    "award_action": ("USAspending", AwardAction, "award_action", "transaction_id", 0),
    "award_window": ("USAspending", AwardWindow, "award_window", "window_id", 1),
    "award_funding": ("USAspending", AwardFunding, "award_funding", "award_id", 0),
    "award_funding_control": ("USAspending", AwardFundingControl, "award_funding_control", "award_id", 0),
    "federal_account_year": ("USAspending", FederalAccountYear, "federal_account_year", "account_year_id", 0),
    "account_year_gap": ("USAspending", AccountYearGap, "account_year_gap", "account_year_id", 0),
    "fund_code": ("USAspending", FundCodeRecord, "fund_code", "fund_code", 0),
    "fund_code_listing": ("USAspending", FundCodeListing, "fund_code_listing", "fund_code", 0),
    "treasury_account": ("USAspending", TreasuryAccount, "treasury_account", "treasury_account", 0),
    "treasury_account_year": ("USAspending", TreasuryAccountYear, "treasury_account_year", "account_year_id", 0),
    "recipient_profile": ("USAspending", RecipientProfile, "recipient_profile", "uei", 0),
    "recipient_family": ("USAspending", RecipientFamily, "recipient_family", "family_id", 0),
    "law_text": ("GovInfo", LawText, "law_text", "law_id", 0),
    "enacted_law": ("Congress", EnactedLaw, "enacted_law", "law_id", 0),
    "lda_filing": ("LDA", LdaFiling, "lda_filing", "filing_uuid", 0),
    "fec_committee": ("FEC", FecCommittee, "fec_committee", "committee_id", 0),
    "fec_report": ("FEC", FecReport, "fec_report", "report_id", 1),
    "fec_disbursement": ("FEC", FecDisbursement, "fec_disbursement", "sub_id", 1),
    "bill": ("Congress", Bill, "legislation", "bill_id", 0),
    "bill_relations": ("Congress", BillRelations, "bill_relation_list", "bill_id", 0),
}
# Where the source publishes one profile per period, the later period wins whatever order it arrives in.
SOURCE_ORDER = {"fec_committee": "cycle"}
CHILDREN = {
    "award_window": {"transactions": ("award_window_action", lambda v: v.model_dump())},
    "award_funding": {"lines": ("award_funding_line", lambda v: v.model_dump()),
                      "fund_codes": ("award_fund_code", lambda v: v.model_dump())},
    "award_funding_control": {"accounts": ("award_control_account", lambda v: v.model_dump())},
    "recipient_profile": {"alternate_names": ("recipient_alternate_name", lambda v: dict(name=v)),
                          "parents": ("recipient_parent", lambda v: v.model_dump())},
    "recipient_family": {"members": ("recipient_family_member", lambda v: v.model_dump())},
    "fund_code": {"laws": ("fund_code_law", lambda v: v.model_dump())},
    "fund_code_listing": {"accounts": ("fund_code_account", lambda v: v.model_dump())},
    "law_text": {"provisions": ("law_provision", lambda v: v.model_dump())},
    "lda_filing": {"issues": ("lda_issue", lambda v: dict(topic=v)),
                   "citations": ("lda_bill_citation", lambda v: v.model_dump())},
    "bill_relations": {"relations": ("bill_relation", lambda v: v.model_dump())},
    "bill": {"committees": ("legislation_committee", lambda v: v.model_dump())},
}


# Fields added after captures existed. Leaving them out when empty keeps the hash of every older capture,
# so loading one again is still recognized as unchanged.
ADDED = {"fund_code": None, "fund_codes": [], "source_rows": None, "source_reductions": None}


def revision(record):
    """Hash of normalized field values, independent of page order and retrieval time."""
    def norm(value):
        if isinstance(value, dict):
            return {k: norm(v) for k, v in value.items() if k not in ADDED or v != ADDED[k]}
        if isinstance(value, list):
            return [norm(v) for v in value]
        if isinstance(value, Decimal):
            return format(value.quantize(Decimal("0.01")), "f")
        if isinstance(value, datetime):
            return value.timestamp()
        if isinstance(value, date):
            return value.isoformat()
        return value
    return sha256(json.dumps(norm(record.model_dump()), sort_keys=True).encode()).hexdigest()
