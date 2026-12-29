"""Contract actions for one exact recipient, and the federal accounts that funded known awards.

Names, descriptions and raw responses are discarded. Outlays are not kept: agencies report them as
running totals within a fiscal year, so adding the monthly rows would count the same money again.
"""
from collections import Counter
from datetime import date
from decimal import Decimal
import re

from usaspending import BASE, CATEGORIES, HISTORY, SEARCH

from .transport import Capture, money, require, text

FUNDING = BASE + "awards/funding/"
PER_PAGE = 100
MAX_PAGES = 10
MAX_DAYS = 92
MAX_AWARDS = 120
MAX_ACCOUNT_YEARS = 60
FIRST, LAST = date(2023, 1, 1), date(2025, 12, 31)
FISCAL_YEARS = range(2023, 2026)
UEI = re.compile(r"[A-Z0-9]{12}")
AWARD = re.compile(r"CONT_AWD_[A-Za-z0-9_.-]+")
ACCOUNT = re.compile(r"[0-9]{3}-[0-9]{4}")


def _pages(out, url, query):
    for number in range(1, MAX_PAGES + 1):
        body, page = out.post(url, dict(query, limit=PER_PAGE, page=number))
        rows, meta = body["results"], body["page_metadata"]
        require(meta["page"] == number and isinstance(rows, list) and len(rows) <= PER_PAGE, "Invalid page")
        require(type(meta["hasNext"]) is bool and (rows or not meta["hasNext"]), "Inconsistent continuation")
        for row in rows:
            yield row, page
        if not meta["hasNext"]:
            return
    raise ValueError("Page budget exceeded")


def _award(out, award_id):
    require(AWARD.fullmatch(award_id), "Unexpected award")
    body, page = out.get(f"{BASE}awards/{award_id}/")
    require(body["generated_unique_award_id"] == award_id, "Unexpected award")
    recipient = body["recipient"]
    return body, recipient["recipient_uei"], page, bool(CATEGORIES.intersection(recipient["business_categories"]))


def capture_window(uei, start, end, transport):
    """Every contract action for one UEI in a date range, or nothing at all.

    Search results have no transaction ID. For each award, the search rows and the award's own history
    must list the same actions in the window. That proves the match and exposes rows lost in paging.
    """
    require(UEI.fullmatch(uei), "Invalid UEI")
    require(FIRST <= start <= end <= LAST, "Outside pilot")
    require((end - start).days < MAX_DAYS, f"Use a window of at most {MAX_DAYS} days")
    out = Capture("USAspending", dict(recipient_uei=uei, start=str(start), end=str(end)), transport)
    query = dict(filters=dict(recipient_search_text=[uei], award_type_codes=list("ABCD"),
                              time_period=[dict(start_date=str(start), end_date=str(end))]),
                 fields=["Action Date", "Transaction Amount", "Recipient UEI", "Mod", "Awarding Agency"],
                 sort="Action Date", order="asc")
    awards = {}
    for row, _ in _pages(out, SEARCH, query):
        require(UEI.fullmatch(row["Recipient UEI"] or ""), "Search recipient unresolved")
        if row["Recipient UEI"] != uei:
            out.skip("other_recipient")  # The search also matches related recipients; those need their own review.
            continue
        require(start <= date.fromisoformat(row["Action Date"]) <= end, "Unexpected search scope")
        action = (row["Action Date"], text(row["Mod"]), money(row["Transaction Amount"]))
        awards.setdefault(row["generated_internal_id"], []).append((action, text(row["Awarding Agency"])))
    require(len(awards) <= MAX_AWARDS, "Use a shorter window")

    # Some awards omit the categories, so one award for this exact UEI must state that it is an organization.
    details = {award_id: _award(out, award_id) for award_id in sorted(awards)}
    require(all(d[1] == uei for d in details.values()), "Award recipient mismatch")
    require(not details or any(d[3] for d in details.values()), "Organization status unresolved")

    found = {}
    for award_id, hits in sorted(awards.items()):
        agencies = {agency for _, agency in hits}
        require(len(agencies) == 1, "Awarding agency is ambiguous")
        history = []
        for row, page in _pages(out, HISTORY, dict(award_id=award_id, sort="action_date", order="desc")):
            when = date.fromisoformat(row["action_date"])
            if when < start:
                break
            if when <= end:
                require(row["type"] in ("A", "B", "C", "D"), "Unexpected transaction type")
                history.append(((row["action_date"], text(row["modification_number"]),
                                 money(row["federal_action_obligation"])), row["id"], page))
        require(Counter(a for a, _ in hits) == Counter(a for a, _, _ in history),
                "Search and award history disagree")
        for (day, modification, amount), key, page in history:
            require(isinstance(key, str) and key.startswith("CONT_TX_"), "Invalid transaction ID")
            require(key not in found, "Repeated transaction")
            found[key] = Decimal(amount)
            out.add("award_action", key, page, dict(
                transaction_id=key, award_id=award_id, recipient_uei=uei, awarding_agency=next(iter(agencies)),
                action_date=day, modification=modification, obligation=amount))
    window = f"{uei}:{start}:{end}"
    # Dated by the first search page, so an action seen while paging is never older than its window.
    out.add("award_window", window, 0, dict(
        window_id=window, recipient_uei=uei, start_date=str(start), end_date=str(end),
        net_obligation=money(sum(found.values(), Decimal(0))),
        transactions=[dict(transaction_id=k) for k in sorted(found)]))
    return out.result()


def _codes(detail):
    """The award page's own obligations per fund code, kept to check the funding lines."""
    totals = {}
    for row in detail.get("account_obligations_by_defc") or []:
        if row["code"]:
            require(row["code"] not in totals, "Repeated fund code")
            totals[row["code"]] = money(row["amount"])
    return [dict(fund_code=c, obligation=v) for c, v in sorted(totals.items())]


def capture_funding(award_ids, transport):
    """Account obligations reported against each award, and the yearly totals of those accounts.

    USAspending states this link per award, not per action, so no transaction is ever attributed.
    """
    award_ids = sorted(set(award_ids))
    require(0 < len(award_ids) <= 50, "Request between 1 and 50 awards")
    out = Capture("USAspending", dict(awards=award_ids), transport)
    wanted = set()
    details = {award_id: _award(out, award_id) for award_id in award_ids}
    organizations = {d[1] for d in details.values() if d[3]}
    for award_id, (detail, uei, page, _) in details.items():
        require(uei in organizations, "Organization status unresolved")
        if detail["total_account_obligation"] is None:
            out.skip("no_account_data")
            continue
        lines, made_of = {}, {}
        for row, _ in _pages(out, FUNDING, dict(award_id=award_id, sort="reporting_fiscal_date", order="asc")):
            if row["transaction_obligated_amount"] is None:
                continue  # An outlay-only row.
            # Even omitted amounts that net to zero could change program or fiscal-year totals.
            require(ACCOUNT.fullmatch(row["federal_account"] or ""), "Funding line lacks a federal account")
            code, name = row["program_activity_code"], row["program_activity_name"]
            key = (row["federal_account"], text(row["account_title"]), code or "", " ".join((name or "").split()),
                   row["reporting_fiscal_year"], row["reporting_fiscal_month"], row.get("disaster_emergency_fund_code") or "")
            # Rows carry no identifier and genuine rows can be identical, so they are summed, never deduplicated.
            # How many rows went into the sum, and their reductions, are kept: a net line would otherwise hide a reversal.
            amount = Decimal(money(row["transaction_obligated_amount"]))
            lines[key] = lines.get(key, 0) + amount
            count, reductions = made_of.get(key, (0, Decimal(0)))
            made_of[key] = count + 1, reductions + min(amount, 0)
        out.add("award_funding", award_id, page, dict(
            award_id=award_id, recipient_uei=uei, total_obligation=money(detail["total_obligation"]),
            account_obligation=money(detail["total_account_obligation"]),
            fund_codes=_codes(detail),
            lines=[dict(federal_account=a, account_title=t, program_activity_code=c or None, program_activity_name=n or None,
                        fiscal_year=y, fiscal_period=p, obligation=money(v), fund_code=d or None,
                        source_rows=made_of[a, t, c, n, y, p, d][0], source_reductions=money(made_of[a, t, c, n, y, p, d][1])) for (a, t, c, n, y, p, d), v in sorted(lines.items())]))
        wanted |= {(key[0], key[4]) for key in lines if key[4] in FISCAL_YEARS}
    require(len(wanted) <= MAX_ACCOUNT_YEARS, "Request fewer awards")
    for account, year in sorted(wanted):
        body, page = out.get(f"{BASE}federal_accounts/{account}/", dict(fiscal_year=year))
        require(body["federal_account_code"] == account and int(body["fiscal_year"]) == year, "Unexpected account")
        if (body["total_budgetary_resources"] is None or body["total_obligated_amount"] is None
                or not body["children"] or any(c["budgetary_resources_amount"] is None or c["obligated_amount"] is None
                                               for c in body["children"])):
            out.skip("account_year_not_reported")
            out.add("account_year_gap", f"{account}:{year}", page, dict(
                account_year_id=f"{account}:{year}", federal_account=account, fiscal_year=year))
            continue
        totals = {}
        for total, part in (("total_budgetary_resources", "budgetary_resources_amount"),
                            ("total_obligated_amount", "obligated_amount")):
            totals[total] = money(body[total])
            require(sum(Decimal(money(c[part])) for c in body["children"]) == Decimal(totals[total]),
                    "Treasury accounts do not add up to the federal account")
        key = f"{account}:{year}"
        out.add("federal_account_year", key, page, dict(
            account_year_id=key, federal_account=account, fiscal_year=year, title=text(body["account_title"]),
            agency=text(body["parent_agency_name"]), budgetary_resources=totals["total_budgetary_resources"],
            obligated=totals["total_obligated_amount"]))
    return out.result()
