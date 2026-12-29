"""PAC-to-committee contributions from OpenFEC. Payee names, addresses and individuals are discarded."""
import re

from .transport import Capture, money, require, text

BASE = "https://api.open.fec.gov/v1/"
PER_PAGE = 100
MAX_PAGES = 60
LINE = "F3X-23"  # Contributions to federal candidates and committees and other political committees.
LAST_DAY = "2025-12-31"
COMMITTEE = re.compile(r"C[0-9]{8}")


def _committee(row, cycle):
    """Profiles change between two-year cycles, so each one says which cycle it describes."""
    require(type(cycle) is int, "Committee profile has no cycle")
    return dict(committee_id=text(row["committee_id"]), name=text(row["name"]), cycle=cycle,
                committee_type=text(row["committee_type"]), designation=row.get("designation"),
                organization_type=row.get("organization_type"),
                connected_organization=row.get("affiliated_committee_name"))


def capture(committee_id, cycle, transport):
    """One PAC and two-year period: its profile, every report version and itemized line 23."""
    require(COMMITTEE.fullmatch(committee_id), "Invalid committee ID")
    require(cycle in (2024, 2026), "Outside pilot")
    out = Capture("FEC", dict(committee_id=committee_id, cycle=cycle), transport)

    body, page = out.get(f"{BASE}committee/{committee_id}/")
    require(len(body["results"]) == 1, "Committee not found")
    profile = _committee(body["results"][0], max(body["results"][0]["cycles"]))
    require(profile["committee_id"] == committee_id, "Unexpected committee")
    out.add("fec_committee", committee_id, page, profile)

    in_scope, later = set(), set()
    for number in range(1, MAX_PAGES + 1):
        body, page = out.get(f"{BASE}committee/{committee_id}/reports/",
                             dict(cycle=cycle, per_page=PER_PAGE, page=number, sort="coverage_end_date"))
        for row in body["results"]:
            require(row["committee_id"] == committee_id, "Unexpected committee")
            file_number = row["file_number"]
            require(type(file_number) is int and type(row["most_recent"]) is bool, "Invalid report version")
            require(row["coverage_start_date"] and row["coverage_end_date"], "Report has no coverage dates")
            start, end = str(row["coverage_start_date"])[:10], str(row["coverage_end_date"])[:10]
            if start > LAST_DAY:
                later.add(file_number)
                out.skip("report_after_2025")
                continue
            require(file_number not in in_scope, "Repeated report")
            in_scope.add(file_number)
            key = f"{committee_id}:{file_number}"
            refunds, latest = row.get("fed_candidate_contribution_refunds_period"), row.get("most_recent_file_number")
            out.add("fec_report", key, page, dict(
                report_id=key, committee_id=committee_id, file_number=file_number,
                report_type=text(row["report_type"]), report_year=int(row["report_year"]),
                coverage_start=start, coverage_end=end, most_recent=row["most_recent"],
                contributions_reported=money(row["fed_candidate_committee_contributions_period"]),
                # Line 16: refunds of contributions this committee made. Null means not stated, not zero.
                refunds_reported=None if refunds is None else money(refunds),
                amendment_chain=[int(n) for n in row.get("amendment_chain") or []],
                superseded_by=int(latest) if latest and int(latest) != file_number else None))
        pages = body["pagination"]["pages"]
        require(type(pages) is int, "Invalid page")
        if number >= pages:
            break
    else:
        raise ValueError("Page budget exceeded")

    # Schedule B uses keyset paging: both cursor values from last_indexes go into the next request.
    cursor, seen, recipients = {}, set(), {}
    for number in range(1, MAX_PAGES + 1):
        body, page = out.get(f"{BASE}schedules/schedule_b/", dict(
            committee_id=committee_id, two_year_transaction_period=cycle, line_number=LINE,
            per_page=PER_PAGE, sort="disbursement_date", **cursor))
        rows = body["results"]
        for row in rows:
            require(row["committee_id"] == committee_id and str(row["line_number"]) == "23",
                    "Unexpected transaction scope")
            sub_id = text(row["sub_id"])
            require(sub_id not in seen, "Repeated transaction")
            seen.add(sub_id)
            recipient = row["recipient_committee_id"]
            if row["file_number"] in later:
                out.skip("transaction_after_2025")
            elif row.get("entity_type") == "IND" or not recipient or not COMMITTEE.fullmatch(recipient):
                out.skip("no_recipient_committee")
            elif not row["disbursement_date"] or not row["transaction_id"]:
                out.skip("incomplete_transaction")
            elif row["file_number"] not in in_scope:
                out.skip("report_not_listed")
            else:
                out.add("fec_disbursement", sub_id, page, dict(
                    sub_id=sub_id, committee_id=committee_id, recipient_committee_id=recipient,
                    candidate_id=row.get("candidate_id"), file_number=row["file_number"],
                    transaction_id=text(row["transaction_id"]), paid_on=str(row["disbursement_date"])[:10],
                    amount=money(row["disbursement_amount"]), memo=row["memo_code"] == "X"))
                if other := row.get("recipient_committee"):
                    if other.get("name") and other.get("committee_id") == recipient:
                        recipients.setdefault(recipient, (page, _committee(other, other["cycle"])))
        if len(rows) < PER_PAGE:
            break
        cursor = {k: v for k, v in (body["pagination"]["last_indexes"] or {}).items() if v is not None}
        require(len(cursor) == 2, "Missing page cursor")
    else:
        raise ValueError("Page budget exceeded")
    for key, (page, fields) in recipients.items():
        if key != committee_id:
            out.add("fec_committee", key, page, fields)
    return out.result()
