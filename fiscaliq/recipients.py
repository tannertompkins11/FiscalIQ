"""Names and stated parents of contract recipients, and yearly contract totals across a corporate family.

USAspending records a parent on every contract action, so a recipient's parent can differ from one year to the
next. A recipient's profile lists every parent it ever had, without dates. The list of a parent's present
children ignores the year asked for. So only the yearly search says who belonged where, and when.

A stated parent is evidence for a reviewer. It never approves a mapping. Addresses are discarded.
"""
from decimal import Decimal

from usaspending import BASE

from .spending import FISCAL_YEARS, UEI
from .transport import Capture, money, require, text

SEARCH = BASE + "recipient/"
MEMBERS = BASE + "search/spending_by_category/recipient/"
TOTAL = BASE + "search/spending_over_time/"
YEARS = FISCAL_YEARS  # The same three numbers, read here as calendar years.
PER_PAGE = 100
MAX_PAGES = 20
MAX_REQUESTS = 60
ORGANIZATION = {"category_business", "corporate_entity_not_tax_exempt", "corporate_entity_tax_exempt",
                "limited_liability_corporation", "nonprofit", "partnership_or_limited_liability_partnership"}
# An individual can own a business outright, and then its name is a person's name.
PERSON = {"individuals", "sole_proprietorship"}
# The same recipient can appear as a child, a parent and on its own. The child's profile lists the parents.
LEVELS = "CRP"
# The source adds amounts as floating-point numbers, so its two totals can differ by rounding.
ROUNDING = Decimal("0.01")


def capture_profiles(ueis, transport):
    """The name, other reported names and every stated parent of each recipient."""
    ueis = sorted(set(ueis))
    require(0 < len(ueis) <= 40, "Request between 1 and 40 recipients")
    out = Capture("USAspending", dict(recipients=ueis), transport)
    for uei in ueis:
        require(UEI.fullmatch(uei), "Invalid UEI")
        body, _ = out.post(SEARCH, dict(keyword=uei, limit=50, page=1))
        require(body["page_metadata"]["hasNext"] is False, "Too many matches for one identifier")
        found = {}
        for row in body["results"]:
            if row["uei"] == uei:
                level = row["recipient_level"]
                require(level in LEVELS and level not in found, "Unexpected recipient level")
                found[level] = text(row["id"])
        if not found:
            out.skip("recipient_not_listed")
            continue
        names, parents, types, first = [], {}, set(), None
        for level in sorted(found, key=LEVELS.index):
            detail, page = out.get(f"{SEARCH}{found[level]}/", dict(year="all"))
            require(detail["uei"] == uei, "Unexpected recipient")
            first = page if first is None else first
            types |= set(detail["business_types"] or [])
            names += [text(n) for n in [detail["name"], *(detail["alternate_names"] or [])]]
            for parent in detail["parents"] or []:
                if parent["parent_uei"] is None or not parent["parent_name"]:
                    out.skip("parent_without_identifier")
                elif parent["parent_uei"] != uei:
                    require(UEI.fullmatch(parent["parent_uei"]), "Invalid parent")
                    parents.setdefault(parent["parent_uei"], text(parent["parent_name"]))
        if types & PERSON or not types & ORGANIZATION:
            out.skip("organization_status_unresolved")  # Nothing about this recipient is kept.
            continue
        out.add("recipient_profile", uei, first, dict(
            uei=uei, name=names[0], alternate_names=sorted(set(names[1:]) - {names[0]}),
            parents=[dict(parent_uei=k, parent_name=v) for k, v in sorted(parents.items())]))
    return out.result()


def capture_families(wanted, transport):
    """Contract obligations in one calendar year for every recipient found by one identifier.

    The source matches the identifier against the recipient and against the parent recorded on each action.
    A recipient's own row is therefore its whole year. Another recipient's row covers only its actions under
    this parent. A second endpoint states the total for the same search, and the rows must add up to it.
    """
    wanted = sorted(set(wanted))
    require(0 < len(wanted) <= MAX_REQUESTS, f"Request between 1 and {MAX_REQUESTS} recipient-years")
    out = Capture("USAspending", dict(families=[f"{uei}:{year}" for uei, year in wanted]), transport)
    for uei, year in wanted:
        require(UEI.fullmatch(uei) and year in YEARS, "Outside pilot")
        filters = dict(recipient_search_text=[uei], award_type_codes=list("ABCD"),
                       time_period=[dict(start_date=f"{year}-01-01", end_date=f"{year}-12-31")])
        members, seen, unidentified, rows, first = {}, set(), Decimal(0), 0, None
        for number in range(1, MAX_PAGES + 1):
            body, page = out.post(MEMBERS, dict(filters=filters, limit=PER_PAGE, page=number))
            first, meta = page if first is None else first, body["page_metadata"]
            require(meta["page"] == number and type(meta["hasNext"]) is bool and len(body["results"]) <= PER_PAGE
                    and (body["results"] or not meta["hasNext"]), "Invalid page")
            for row in body["results"]:
                amount, rows = Decimal(money(row["amount"])), rows + 1
                if row["uei"] is None:
                    unidentified += amount  # Counted, so that the total still holds. The name is not kept.
                    out.skip("member_without_identifier")
                    continue
                require(UEI.fullmatch(row["uei"]), "Invalid member")
                require(row["recipient_id"] and row["recipient_id"] not in seen, "A recipient moved between pages")
                seen.add(row["recipient_id"])
                member = members.setdefault(row["uei"], [text(row["name"]), Decimal(0)])
                member[1] += amount
            if not meta["hasNext"]:
                break
        else:
            raise ValueError("Page budget exceeded")
        body, _ = out.post(TOTAL, dict(group="calendar_year", filters=filters))
        periods = body["results"]
        require(len(periods) == 1 and str(periods[0]["time_period"]["calendar_year"]) == str(year), "Unexpected period")
        stated, listed = Decimal(money(periods[0]["aggregated_amount"])), unidentified + sum(m[1] for m in members.values())
        require(abs(stated - listed) <= ROUNDING * max(rows, 1), "Recipients do not add up to the stated total")
        key = f"{uei}:{year}"
        out.add("recipient_family", key, first, dict(
            family_id=key, searched_uei=uei, year=year, source_rows=rows, stated_total=money(stated),
            unidentified=money(unidentified),
            members=[dict(member_uei=k, name=name, obligation=money(amount)) for k, (name, amount) in sorted(members.items())]))
    return out.result()


def unnamed(conn, limit=40):
    """Loaded recipients without a profile. Approved ones come first."""
    return [r["identifier"] for r in conn.execute("""SELECT e.identifier FROM source_entity e WHERE e.scheme='uei'
        AND NOT EXISTS (SELECT 1 FROM recipient_profile p WHERE p.uei=e.identifier)
        ORDER BY EXISTS (SELECT 1 FROM approved_mapping a WHERE a.scheme='uei' AND a.identifier=e.identifier) DESC, 1 LIMIT %s""", (limit,))]


def searchable(conn, ueis, years):
    """The recipient-years to search, and the UEIs that may not be searched.

    An approved recipient, or a parent the source states for one, is known to be an organization. Without
    named UEIs, the list holds approved recipients whose year is not loaded yet, up to the request limit."""
    approved = {(r["identifier"], r["year"]) for r in conn.execute("""SELECT DISTINCT a.identifier, y AS year FROM approved_mapping a
        CROSS JOIN generate_series(2023, 2025) AS y WHERE a.scheme='uei' AND a.period && daterange(make_date(y, 1, 1), make_date(y + 1, 1, 1))""")}
    if ueis:
        parents = {r["parent_uei"] for r in conn.execute("""SELECT p.parent_uei FROM recipient_parent p JOIN approved_mapping a
            ON a.scheme='uei' AND a.identifier=p.uei""")}
        known = parents | {uei for uei, _ in approved}
        return [(uei, year) for uei in ueis if uei in known for year in years], [uei for uei in ueis if uei not in known]
    loaded = {(r["searched_uei"], r["year"]) for r in conn.execute("SELECT searched_uei, year FROM recipient_family")}
    return sorted(k for k in approved - loaded if k[1] in years)[:MAX_REQUESTS], []
