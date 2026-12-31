"""Contract actions for one exact recipient, and the federal accounts that funded known awards.

Names, descriptions and raw responses are discarded. Outlays are not kept: agencies report them as
running totals within a fiscal year, so adding the monthly rows would count the same money again.
"""
from collections import Counter
from datetime import date
from decimal import Decimal
from functools import partial
import re

from usaspending import BASE, CATEGORIES, HISTORY, SEARCH

from .journal import JournaledCapture
from .transport import Capture, money, require, text

FUNDING = BASE + "awards/funding/"
ROLLUP = BASE + "awards/funding_rollup/"  # One total over every funding row of an award.
ACCOUNTS = BASE + "awards/accounts/"  # The same rows, totalled by federal account.
PER_PAGE = 100
MAX_DAYS = 92
FIRST, LAST = date(2023, 1, 1), date(2025, 12, 31)
FISCAL_YEARS = range(2023, 2026)
UEI = re.compile(r"[A-Z0-9]{12}")
AWARD = re.compile(r"CONT_AWD_[A-Za-z0-9_.-]+")
ACCOUNT = re.compile(r"[0-9]{3}-[0-9]{4}")


# What a journal may keep of each response. Recipient names, addresses and descriptions are not on the list.
KEPT = {
    SEARCH: ("generated_internal_id", "Action Date", "Transaction Amount", "Recipient UEI", "Mod", "Awarding Agency"),
    HISTORY: ("id", "type", "action_date", "modification_number", "federal_action_obligation"),
    FUNDING: ("transaction_obligated_amount", "federal_account", "account_title", "program_activity_code", "program_activity_name",
              "reporting_fiscal_year", "reporting_fiscal_month", "disaster_emergency_fund_code"),
    ACCOUNTS: ("federal_account", "total_transaction_obligated_amount"),
}


def keep(url, body):
    """The fields this connector reads, and nothing else. A missing field stays missing."""
    def pick(row, names):
        return {n: row[n] for n in names if n in row}
    if url in KEPT:
        return dict(results=[pick(r, KEPT[url]) for r in body["results"]], page_metadata=pick(body["page_metadata"], ("page", "hasNext")))
    if url == ROLLUP:
        return pick(body, ("total_transaction_obligated_amount", "federal_account_count"))
    if "/federal_accounts/" in url:
        return dict(pick(body, ("federal_account_code", "fiscal_year", "account_title", "parent_agency_name", "total_budgetary_resources", "total_obligated_amount")),
                    children=[pick(c, ("budgetary_resources_amount", "obligated_amount")) for c in body["children"] or []])
    recipient = body["recipient"]
    return dict(pick(body, ("generated_unique_award_id", "total_obligation", "total_account_obligation")),
                account_obligations_by_defc=[pick(r, ("code", "amount")) for r in body.get("account_obligations_by_defc") or []],
                recipient=dict(recipient_uei=recipient["recipient_uei"], business_categories=sorted(CATEGORIES.intersection(recipient["business_categories"]))))


def journal(path, budget):
    """A capture for `capture_window` or `capture_funding` that can stop and go on later. See journal.py."""
    return partial(JournaledCapture, path=path, keep=keep, budget=budget)


def _pages(out, url, query):
    """Every row of a paged list, with its page and its place on that page."""
    for number in range(1, out.limits["pages"] + 1):
        body, page = out.post(url, dict(query, limit=PER_PAGE, page=number))
        rows, meta = body["results"], body["page_metadata"]
        require(meta["page"] == number and isinstance(rows, list) and len(rows) <= PER_PAGE, "Invalid page")
        require(type(meta["hasNext"]) is bool and (rows or not meta["hasNext"]), "Inconsistent continuation")
        for place, row in enumerate(rows, 1):
            yield row, page, place
        if not meta["hasNext"]:
            return
    raise ValueError("Page budget exceeded; use --resumable for a larger award")


def _award(out, award_id):
    require(AWARD.fullmatch(award_id), "Unexpected award")
    body, page = out.get(f"{BASE}awards/{award_id}/")
    require(body["generated_unique_award_id"] == award_id, "Unexpected award")
    recipient = body["recipient"]
    return body, recipient["recipient_uei"], page, bool(CATEGORIES.intersection(recipient["business_categories"]))


def capture_window(uei, start, end, transport, capture=Capture):
    """Every contract action for one UEI in a date range, or nothing at all.

    Search results have no transaction ID. For each award, the search rows and the award's own history
    must list the same actions in the window. That proves the match and exposes rows lost in paging.
    """
    require(UEI.fullmatch(uei), "Invalid UEI")
    require(FIRST <= start <= end <= LAST, "Outside pilot")
    require((end - start).days < MAX_DAYS, f"Use a window of at most {MAX_DAYS} days")
    out = capture("USAspending", dict(recipient_uei=uei, start=str(start), end=str(end)), transport)
    query = dict(filters=dict(recipient_search_text=[uei], award_type_codes=list("ABCD"),
                              time_period=[dict(start_date=str(start), end_date=str(end))]),
                 fields=["Action Date", "Transaction Amount", "Recipient UEI", "Mod", "Awarding Agency"],
                 sort="Action Date", order="asc")
    awards = {}
    for row, _, _ in _pages(out, SEARCH, query):
        require(UEI.fullmatch(row["Recipient UEI"] or ""), "Search recipient unresolved")
        if row["Recipient UEI"] != uei:
            out.skip("other_recipient")  # The search also matches related recipients; those need their own review.
            continue
        require(start <= date.fromisoformat(row["Action Date"]) <= end, "Unexpected search scope")
        action = (row["Action Date"], text(row["Mod"]), money(row["Transaction Amount"]))
        awards.setdefault(row["generated_internal_id"], []).append((action, text(row["Awarding Agency"])))
    require(len(awards) <= out.limits["awards"], "Use a shorter window")

    # Some awards omit the categories, so one award for this exact UEI must state that it is an organization.
    details = {award_id: _award(out, award_id) for award_id in sorted(awards)}
    require(all(d[1] == uei for d in details.values()), "Award recipient mismatch")
    require(not details or any(d[3] for d in details.values()), "Organization status unresolved")

    found = {}
    for award_id, hits in sorted(awards.items()):
        agencies = {agency for _, agency in hits}
        require(len(agencies) == 1, "Awarding agency is ambiguous")
        history = []
        for row, page, _ in _pages(out, HISTORY, dict(award_id=award_id, sort="action_date", order="desc")):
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


def _amount(row):
    """The row's exact amount, or None for an outlay-only row."""
    value = row["transaction_obligated_amount"]
    return None if value is None else Decimal(money(value))


def _funding_rows(out, award_id):
    """Every funding row that carries an obligation, each exactly once, with its page and place. None if that cannot be shown.

    Rows have no identifier, and the source breaks ties in its sort order differently on each page. So a row can
    come twice while its neighbour never comes. In order of amount the amount at every place is fixed, and only
    rows of equal amount can change places. Such a group is read whole when one page holds all of it. A group
    that crosses a page boundary is read again with a page size that does hold it.
    """
    query = dict(award_id=award_id, sort="transaction_obligated_amount", order="asc")
    found, amounts = [], []
    for row, page, place in _pages(out, FUNDING, query):
        require(place == len(found) % PER_PAGE + 1, "A page before the last was not full")
        require(all(type(row[k]) is int for k in ("reporting_fiscal_year", "reporting_fiscal_month")), "Funding row lacks a period")
        found.append((row, page, place))
        amounts.append(_amount(row))
    count = next((n for n, a in enumerate(amounts) if a is None), len(amounts))  # Outlay-only rows come last.
    require(all(a is None for a in amounts[count:]) and all(a <= b for a, b in zip(amounts[:count], amounts[1:count])),
            "Funding rows are out of order")  # Rows moved between pages while reading.
    first = 0
    for end in range(1, count + 1):
        if end < count and amounts[end] == amounts[first]:
            continue
        if first // PER_PAGE != (end - 1) // PER_PAGE:
            size = next((n for n in range(PER_PAGE, end - first - 1, -1) if first // n == (end - 1) // n), None)
            if size is None:
                return None
            number = first // size + 1
            body, page = out.post(FUNDING, dict(query, limit=size, page=number))
            require(body["page_metadata"]["page"] == number, "Invalid page")
            require(body["page_metadata"]["hasNext"] is (number * size < len(amounts)), "Funding rows changed while reading")
            require([_amount(r) for r in body["results"]] == amounts[(number - 1) * size:number * size], "Funding rows changed while reading")
            found[first:end] = [(body["results"][n % size], page, n % size + 1) for n in range(first, end)]
        first = end
    return found[:count]


def _control(out, award_id):
    """The source's own totals over the same rows: one for the award and one per federal account.

    It works these out itself, not page by page, so they show a lost or repeated row. They also cover rows
    without a fund code, which the total on the award page leaves out. None if the two do not agree."""
    whole, page = out.post(ROLLUP, dict(award_id=award_id))
    accounts = {}
    for row, _, _ in _pages(out, ACCOUNTS, dict(award_id=award_id, sort="federal_account", order="asc")):
        account, amount = row["federal_account"], row["total_transaction_obligated_amount"]
        if not ACCOUNT.fullmatch(account or "") or account in accounts:
            return None
        accounts[account] = Decimal(money(0 if amount is None else amount))  # An account with outlays only.
    total = money(whole["total_transaction_obligated_amount"] or 0)
    if sum(accounts.values()) != Decimal(total) or whole["federal_account_count"] != len(accounts):
        return None
    return page, dict(award_id=award_id, obligation=total, accounts=[dict(federal_account=a, obligation=money(v)) for a, v in sorted(accounts.items())])


def capture_funding(award_ids, transport, capture=Capture):
    """Account obligations reported against each award, and the yearly totals of those accounts.

    USAspending states this link per award, not per action, so no transaction is ever attributed. Each line
    keeps the pages its rows came from and their places there, so anyone can add it up again.
    """
    award_ids = sorted(set(award_ids))
    require(0 < len(award_ids) <= 50, "Request between 1 and 50 awards")
    out = capture("USAspending", dict(awards=award_ids), transport)
    wanted = set()
    details = {award_id: _award(out, award_id) for award_id in award_ids}
    organizations = {d[1] for d in details.values() if d[3]}
    require(organizations, "Organization status unresolved")
    for award_id, (detail, uei, page, _) in details.items():
        if uei not in organizations:
            out.skip("organization_status_unresolved")  # Nothing about this recipient is kept.
            continue
        if detail["total_account_obligation"] is None:
            out.skip("no_account_data")
            continue
        rows = _funding_rows(out, award_id)
        if rows is None:
            out.skip("funding_rows_not_separable")  # More equal amounts than one page can hold.
            continue
        lines = {}
        for row, source, place in rows:
            when = row["reporting_fiscal_year"], row["reporting_fiscal_month"]
            # Even omitted amounts that net to zero could change program or fiscal-year totals.
            require(ACCOUNT.fullmatch(row["federal_account"] or ""), "Funding line lacks a federal account")
            code, name = row["program_activity_code"], row["program_activity_name"]
            key = (row["federal_account"], text(row["account_title"]), code or "", " ".join((name or "").split()),
                   *when, row.get("disaster_emergency_fund_code") or "")
            # Rows carry no identifier and genuine rows can be identical, so they are summed, never deduplicated.
            # How many rows went into the sum, and their reductions, are kept: a net line would otherwise hide a reversal.
            amount = _amount(row)
            part = lines.setdefault(key, {}).setdefault(source, [[], Decimal(0), Decimal(0)])
            part[0].append(place)
            part[1] += amount
            part[2] += min(amount, 0)
        # A rejected control must not look like a legacy single page with no control.
        control = _control(out, award_id)
        if control is None:
            out.skip("award_control_unclear")
            continue
        ordered = sorted(lines.items())
        out.add("award_funding", award_id, page, dict(
            award_id=award_id, recipient_uei=uei, total_obligation=money(detail["total_obligation"]),
            account_obligation=money(detail["total_account_obligation"]),
            fund_codes=_codes(detail),
            lines=[dict(federal_account=a, account_title=t, program_activity_code=c or None, program_activity_name=n or None,
                        fiscal_year=y, fiscal_period=p, obligation=money(sum(v[1] for v in parts.values())), fund_code=d or None,
                        source_rows=sum(len(v[0]) for v in parts.values()), source_reductions=money(sum(v[2] for v in parts.values())))
                   for (a, t, c, n, y, p, d), parts in ordered]),
            line_sources=[[dict(page=source, positions=places, obligation=money(net), reductions=money(down))
                           for source, (places, net, down) in sorted(parts.items())] for _, parts in ordered])
        out.add("award_funding_control", award_id, *control)
        wanted |= {(key[0], key[4]) for key in lines if key[4] in FISCAL_YEARS}
    require(len(wanted) <= out.limits["account_years"], "Request fewer awards")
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
