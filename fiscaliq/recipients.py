"""Names and stated parents of contract recipients, and yearly contract totals across a corporate family.

Annual searches give dated listings. The source rows do not identify the parent on
each action. A profile may supply separate, undated parent identifiers.

A stated parent is evidence for a reviewer. It never approves a mapping. Addresses are discarded.
"""
from collections import Counter
from decimal import Decimal
import re

from usaspending import BASE

from . import entities
from .paging import ordered
from .spending import FISCAL_YEARS, UEI
from .transport import Capture, money, require, text

SEARCH = BASE + "recipient/"
MEMBERS = BASE + "search/spending_by_category/recipient/"
TOTAL = BASE + "search/spending_over_time/"
YEARS = FISCAL_YEARS  # The same three numbers, read here as calendar years.
PER_PAGE = 100
MAX_PAGES = 20
MAX_REQUESTS = 60
# A business alone can be a sole proprietorship. Require an organizational form.
ORGANIZATION = {"corporate_entity_not_tax_exempt", "corporate_entity_tax_exempt",
                "limited_liability_corporation", "nonprofit", "partnership_or_limited_liability_partnership"}
# An individual can own a business outright, and then its name is a person's name.
PERSON = re.compile(r"(?:^|_)(?:individuals?|sole_proprietor(?:s|ships?)?|natural_persons?)(?:_|$)")
# The same recipient can appear as a child, a parent and on its own. The child's profile lists the parents.
LEVELS = ("C", "R", "P")
# The source adds amounts as floating-point numbers, so its two totals can differ by rounding.
ROUNDING = Decimal("0.01")


def _categories(values):
    """Normalize machine labels and their display forms before testing for conflicting evidence."""
    if values is None:
        return set()
    require(isinstance(values, list) and all(isinstance(v, str) and v.strip() for v in values),
            "Invalid business types")
    return {re.sub(r"[^a-z0-9]+", "_", v.casefold()).strip("_") for v in values}


def capture_profiles(ueis, transport):
    """The name, other reported names and every stated parent of each recipient."""
    ueis = sorted(set(ueis))
    require(0 < len(ueis) <= 40, "Request between 1 and 40 recipients")
    out = Capture("USAspending", dict(recipients=ueis), transport)
    for uei in ueis:
        require(UEI.fullmatch(uei), "Invalid UEI")
        body, _ = out.post(SEARCH, dict(keyword=uei, limit=50, page=1))
        require(body["page_metadata"]["hasNext"] is False, "Too many matches for one identifier")
        found, types = {}, set()
        for row in body["results"]:
            if row["uei"] == uei:
                level = row["recipient_level"]
                require(level in LEVELS and level not in found, "Unexpected recipient level")
                identifier = text(row["id"])
                require(re.fullmatch(r"[A-Za-z0-9_-]+", identifier) and identifier not in found.values(),
                        "Invalid recipient identifier")
                found[level] = identifier
                types.update(_categories(row.get("business_types")))
        if not found:
            out.withhold("recipient_profile", uei, "recipient_not_listed")
            continue
        names, parents, first = [], set(), None
        for level in sorted(found, key=LEVELS.index):
            detail, page = out.get(f"{SEARCH}{found[level]}/", dict(year="all"))
            require(detail["uei"] == uei and detail.get("recipient_level", level) == level, "Unexpected recipient")
            categories = _categories(detail["business_types"])
            types.update(categories)
            if not categories & ORGANIZATION:
                continue  # Another level's categories do not establish the origin of these names.
            first = page if first is None else first
            aliases = detail["alternate_names"]
            require(aliases is None or isinstance(aliases, list), "Invalid alternate names")
            names += [text(n) for n in [detail["name"], *(aliases or [])]]
            for parent in detail["parents"] or []:
                if parent["parent_uei"] is None:
                    out.skip("parent_without_identifier")
                elif parent["parent_uei"] != uei:
                    require(UEI.fullmatch(parent["parent_uei"]), "Invalid parent")
                    # A child's evidence cannot establish its parent's legal form. Keep the
                    # relationship, using the identifier in the legacy required name field.
                    parents.add(parent["parent_uei"])
        if not names or any(PERSON.search(t) for t in types):
            out.withhold("recipient_profile", uei, "organization_status_unresolved")  # Nothing about this recipient is kept.
            continue
        out.add("recipient_profile", uei, first, dict(
            uei=uei, name=names[0], alternate_names=sorted(set(names[1:]) - {names[0]}),
            parents=[dict(parent_uei=k, parent_name=k) for k in sorted(parents)]))
    return out.result()


def _members(out, filters):
    """(rows, first page) of one listing, each row exactly once, or None if the source cannot show that.

    The source sorts by amount, and many recipients tie at zero. A zero row lost in a tie leaves every total
    intact. Without an independent count, distinct identifiers on repeat passes do not
    establish completeness. Require each tie to fit on one page and compare full readings."""
    def identity(row):
        return row["recipient_id"], row["uei"], money(row["amount"])

    def read():
        found, settled = ordered(out, MEMBERS, dict(filters=filters), lambda r: Decimal(money(r["amount"])), what="Recipients",
                                 descending=True, limit=PER_PAGE, most=MAX_PAGES, identity=identity)
        known = [row["recipient_id"] for row, _, _ in found if row["recipient_id"] is not None]
        require(all(row["recipient_id"] or row["uei"] is None for row, _, _ in found), "Recipient lacks an identifier")
        distinct = len(set(known)) == len(known)
        require(distinct or not settled, "A recipient moved between pages")
        return found if settled else None
    found = read()
    if found and len(found) > PER_PAGE:
        def content(rows):
            return Counter(identity(row) for row, _, _ in rows)
        again = read()
        if again is None:
            return None
        require(content(again) == content(found), "Recipients changed while reading")
    return None if found is None else ([row for row, _, _ in found], found[0][1] if found else len(out.pages) - 1)


def capture_families(wanted, transport):
    """Contract obligations in one calendar year for every recipient found by one identifier.

    The source matches the identifier against the recipient and against the parent recorded on each action.
    A recipient's own row is therefore its whole year. Another recipient's row covers only its actions under
    this parent. A second endpoint states the total for the same search, and the rows must add up to it.
    A recipient-year that fails is withheld by name and the others go on.
    """
    wanted = sorted(set(wanted))
    require(0 < len(wanted) <= MAX_REQUESTS, f"Request between 1 and {MAX_REQUESTS} recipient-years")
    out = Capture("USAspending", dict(families=[f"{uei}:{year}" for uei, year in wanted]), transport)
    for uei, year in wanted:
        require(UEI.fullmatch(uei) and year in YEARS, "Outside pilot")
        filters = dict(recipient_search_text=[uei], award_type_codes=list("ABCD"),
                       time_period=[dict(start_date=f"{year}-01-01", end_date=f"{year}-12-31")])
        key, listing = f"{uei}:{year}", _members(out, filters)
        if listing is None:
            out.withhold("recipient_family", key, "family_rows_not_separable")
            continue
        rows, first = listing
        members, unidentified = {}, Decimal(0)
        for row in rows:
            amount = Decimal(money(row["amount"]))
            if row["uei"] is None:
                unidentified += amount  # Counted, so that the total still holds. The name is not kept.
                out.skip("member_without_identifier")
                continue
            require(UEI.fullmatch(row["uei"]), "Invalid member")
            # Family listings establish amounts, not the member's organization status.
            members[row["uei"]] = members.get(row["uei"], Decimal(0)) + amount
        body, _ = out.post(TOTAL, dict(group="calendar_year", filters=filters))
        periods = body["results"]
        require(len(periods) == 1 and str(periods[0]["time_period"]["calendar_year"]) == str(year), "Unexpected period")
        stated, listed = Decimal(money(periods[0]["aggregated_amount"])), unidentified + sum(members.values())
        if abs(stated - listed) > ROUNDING * max(len(rows), 1):
            out.withhold("recipient_family", key, "family_total_differs")
            continue
        out.add("recipient_family", key, first, dict(
            family_id=key, searched_uei=uei, year=year, source_rows=len(rows), stated_total=money(stated),
            unidentified=money(unidentified),
            members=[dict(member_uei=k, name=k, obligation=money(amount)) for k, amount in sorted(members.items())]))
    return out.result()


def unnamed(conn, limit=40, retry=False):
    """Loaded recipients without a profile. Approved ones come first. Those the source could not support are left out unless `retry`."""
    return [r["identifier"] for r in conn.execute("""SELECT e.identifier FROM source_entity e WHERE e.scheme='uei'
        AND NOT EXISTS (SELECT 1 FROM recipient_profile p WHERE p.uei=e.identifier)
        AND (%s OR NOT EXISTS (SELECT 1 FROM refresh_standing r WHERE r.record_type='recipient_profile' AND r.native_id=e.identifier AND r.standing='never_loaded'))
        ORDER BY EXISTS (SELECT 1 FROM approved_mapping a WHERE a.scheme='uei' AND a.identifier=e.identifier) DESC, 1 LIMIT %s""", (retry, limit))]


def searchable(conn, ueis, years, retry=False):
    """The recipient-years to search, and the UEIs that may not be searched.

    An approved recipient, or a parent the source states for one, is known to be an organization. Without
    named UEIs, the list holds approved recipients whose year is not loaded yet, up to the request limit. A
    year the source could not support before is left out of that list unless `retry`: the same request would
    be refused again, and enough of them would leave no room for the others."""
    approved = {(r["identifier"], r["year"]) for r in conn.execute("""SELECT DISTINCT a.identifier, y AS year FROM approved_mapping a
        CROSS JOIN generate_series(2023, 2025) AS y WHERE a.scheme='uei' AND a.period && daterange(make_date(y, 1, 1), make_date(y + 1, 1, 1))""")}
    if ueis:
        parents = {r["parent_uei"] for r in conn.execute("""SELECT p.parent_uei FROM recipient_parent p JOIN approved_mapping a
            ON a.scheme='uei' AND a.identifier=p.uei""")}
        known = parents | {uei for uei, _ in approved}
        return [(uei, year) for uei in ueis if uei in known for year in years], [uei for uei in ueis if uei not in known]
    loaded = {(r["searched_uei"], r["year"]) for r in conn.execute("SELECT searched_uei, year FROM recipient_family")}
    if not retry:
        loaded |= {(uei, int(year)) for uei, year in (r.split(":") for r in entities.unsupported(conn, "recipient_family"))}
    return sorted(k for k in approved - loaded if k[1] in years)[:MAX_REQUESTS], []
