"""Independent pandas recomputation of the SQL totals, and a reproducible analytic export."""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path

import pandas as pd

from . import db

MEASURES = ["obligations", "lobbying", "outside_income", "contributions"]


def _frame(conn, query):
    cur = conn.execute(query)
    return pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description])


def _cents(series):
    # Preserve arbitrary-size integer cents across group sums and outer joins.
    return pd.Series([int(v * 100) for v in series], index=series.index, dtype=object)


def _contested(conn):
    """Accepted evidence that a different, unorderable observation contradicts."""
    settled = {(r["kept"], other, r["basis"], r["order_at"]) for r in conn.execute("SELECT * FROM contested_resolution") for other in r["rejected"]}
    replaced = {}
    for r in conn.execute("SELECT previous, max(id) AS id FROM revision_event WHERE outcome='revised' GROUP BY previous"):
        replaced[r["previous"]] = r["id"]
    return {r["id"] for r in conn.execute("""SELECT p.id, e.id AS event, e.observed, p.source_version, p.last_seen_at, e.basis,
        e.source_version AS version, e.seen_at FROM revision_event e JOIN provenance p ON p.id=e.previous WHERE e.outcome='conflict'""")
            if (r["version"] == r["source_version"] if r["basis"] == "source_version" else r["seen_at"] == r["last_seen_at"])
            and replaced.get(r["id"], 0) < r["event"]
            and (r["id"], r["observed"], r["basis"], r["version"] if r["basis"] == "source_version" else r["seen_at"]) not in settled}


def _approvals(conn):
    """Approvals in force, read from the review log. In production only an authenticated reviewer's count."""
    synthetic = db.dataset_kind(conn) == "synthetic"
    log = conn.execute("SELECT * FROM mapping_review ORDER BY id").fetchall()
    revoked = {r["revokes"] for r in log}
    return [dict(review_id=r["id"], scheme=r["scheme"], identifier=r["identifier"], org_id=r["org_id"], first=r["valid_from"],
                 stop=r["valid_to"] + timedelta(days=1) if r["valid_to"] else date(9999, 1, 1))
            for r in log if r["decision"] == "approved" and r["id"] not in revoked and (synthetic or r["login"])]


def approval_differences(conn):
    """Approvals the SQL views use that the review log does not support, and the reverse."""
    used = {(r["review_id"], r["scheme"], r["identifier"], r["org_id"], r["first"], r["stop"]) for r in conn.execute(
        """SELECT review_id, scheme, identifier, org_id, lower(period) AS first, coalesce(upper(period), date '9999-01-01') AS stop
           FROM approved_mapping""")}
    logged = {tuple(m[k] for k in ("review_id", "scheme", "identifier", "org_id", "first", "stop")) for m in _approvals(conn)}
    return sorted(used ^ logged)


def _actions(conn, contested):
    """Contract actions, without those a later complete listing of the same recipient and dates omits."""
    actions = _frame(conn, """SELECT a.evidence, transaction_id, award_id, recipient_uei, action_date, obligation, last_seen_at
        FROM award_action a JOIN provenance p ON p.id=a.evidence""")
    windows = {}
    for w in conn.execute("""SELECT w.*, p.last_seen_at, array(SELECT transaction_id FROM award_window_action l
            WHERE l.window_id=w.window_id) AS listed FROM award_window w JOIN provenance p ON p.id=w.evidence"""):
        if w["evidence"] in contested:
            continue
        windows.setdefault(w["recipient_uei"], []).append((w["start_date"], w["end_date"], w["last_seen_at"], set(w["listed"])))
    keep = [a.evidence not in contested and not any(
        start <= a.action_date <= end and seen > a.last_seen_at and a.transaction_id not in listed
        for start, end, seen, listed in windows.get(a.recipient_uei, ())) for a in actions.itertuples()]
    return actions[pd.Series(keep, index=actions.index, dtype=bool)]


def _current_reports(conn, contested, held):
    """Reports that no other loaded report supersedes or overlaps."""
    rows = conn.execute("SELECT * FROM fec_report").fetchall()
    replaced = {(r["committee_id"], n) for r in rows for n in r["amendment_chain"] if n != r["file_number"]}
    rows = [r for r in rows if r["most_recent"] and r["superseded_by"] in (None, r["file_number"])
            and (r["committee_id"], r["file_number"]) not in replaced]
    clear = [r for r in rows if r["evidence"] not in contested and (r["committee_id"], r["file_number"]) not in held
             and not any(o is not r and o["committee_id"] == r["committee_id"] and o["coverage_start"] <= r["coverage_end"]
                         and r["coverage_start"] <= o["coverage_end"] for o in rows)]
    return pd.DataFrame([(r["committee_id"], r["file_number"], r["contributions_reported"]) for r in clear],
                        columns=["committee_id", "file_number", "contributions_reported"])


def _controls(conn, contested):
    """{award: {account: cents}} from the source's own totals, where nothing contradicts them."""
    found = {r["award_id"]: {} for r in conn.execute("SELECT award_id, evidence FROM award_funding_control") if r["evidence"] not in contested}
    for r in conn.execute("SELECT * FROM award_control_account"):
        if r["award_id"] in found:
            found[r["award_id"]][r["federal_account"]] = int(r["obligation"] * 100)
    return found


def control_failures(conn):
    """{award: reason} for awards whose lines the source's own totals contradict, or cannot vouch for."""
    controls, lines, pages = _controls(conn, _contested(conn)), {}, {}
    totals = {r["award_id"]: int(r["obligation"] * 100) for r in conn.execute("SELECT award_id, obligation FROM award_funding_control")}
    for r in conn.execute("SELECT award_id, federal_account, obligation FROM award_funding_line"):
        _add(lines.setdefault(r["award_id"], {}), r["federal_account"], r)
    for r in conn.execute("SELECT evidence, page_id FROM funding_line_source"):
        pages.setdefault(r["evidence"], set()).add(r["page_id"])
    result = {}
    for award in conn.execute("SELECT award_id, evidence FROM award_funding").fetchall():
        key, stated = award["award_id"], controls.get(award["award_id"])
        if stated is None:
            if key in totals or len(pages.get(award["evidence"], ())) != 1:
                result[key] = "control_missing"
        elif (sum(stated.values()) != totals[key] or lines.get(key, {}).keys() - stated.keys()
              or any(lines.get(key, {}).get(a, 0) != cents for a, cents in stated.items())):
            result[key] = "control_differs"
    return result


def scopes(conn):
    """{award: (scope, uncoded control, coded, uncoded)} in cents, from the lines and the two stated totals."""
    contested, failed, parts, result = _contested(conn), control_failures(conn), {}, {}
    controls = _controls(conn, contested)
    for r in conn.execute("SELECT award_id, fund_code, obligation FROM award_funding_line"):
        _add(parts, (r["award_id"], r["fund_code"] is not None), r)
    for award in conn.execute("SELECT award_id, account_obligation, evidence FROM award_funding"):
        key = award["award_id"]
        if key not in controls or award["evidence"] in contested:
            continue
        stated, coded, uncoded = int(award["account_obligation"] * 100), parts.get((key, True), 0), parts.get((key, False), 0)
        scope = "unproven" if key in failed else "whole" if coded + uncoded == stated else "coded_only" if coded == stated else "differs"
        result[key] = scope, sum(controls[key].values()) - stated, coded, uncoded
    return result


def control_differences(conn):
    """Awards that the views hold, or whose stated total they explain, differently from this calculation."""
    held = {(r["award_id"],): r["reason"] for r in conn.execute("SELECT * FROM funding_control_failure")}
    scope = {(r["award_id"], "scope"): (r["scope"], int(r["uncoded_control"] * 100), int(r["coded"] * 100), int(r["uncoded"] * 100))
             for r in conn.execute("SELECT * FROM award_funding_scope")}
    return _unequal(held, {(k,): v for k, v in control_failures(conn).items()}) + _unequal(scope, {(k, "scope"): v for k, v in scopes(conn).items()})


def _funding_rows(conn):
    """Usable funding lines with their owner, without the SQL views."""
    contested, unproven = _contested(conn), control_failures(conn)
    maps = [m for m in _approvals(conn) if m["scheme"] == "uei"]

    def owner(uei, day):
        return next((m["org_id"] for m in maps if m["identifier"] == uei and m["first"] <= day < m["stop"]), None)

    held, recipients = set(), {}
    for a in _actions(conn, contested).itertuples():
        org = owner(a.recipient_uei, a.action_date)
        recipients.setdefault(a.award_id, set()).add(a.recipient_uei)
        if org:
            held.add((a.award_id, org))
    lines = {}
    for row in conn.execute("SELECT * FROM award_funding_line"):
        lines.setdefault(row["award_id"], []).append(row)
    for award in conn.execute("SELECT * FROM award_funding").fetchall():
        if award["award_id"] in unproven or recipients.get(award["award_id"]) != {award["recipient_uei"]}:
            continue
        rows = lines.get(award["award_id"], [])
        if award["evidence"] in contested or sum(int(r["obligation"] * 100) for r in rows) != int(award["account_obligation"] * 100):
            continue
        for r in rows:
            month = r["fiscal_period"] + 9  # Period 1 is October of the previous calendar year.
            end = date(r["fiscal_year"] - 1 + month // 12, month % 12 + 1, 1) - timedelta(days=1)
            org = owner(award["recipient_uei"], end)
            if org and (r["award_id"], org) in held:
                yield org, end, r


def _add(totals, key, row):
    totals[key] = totals.get(key, 0) + int(row["obligation"] * 100)


def funding(conn):
    """Account obligations in cents by organization, fiscal year and account."""
    totals = {}
    for org, _, r in _funding_rows(conn):
        _add(totals, (org, r["fiscal_year"], r["federal_account"]), r)
    return totals


def _link_rows(conn):
    """(organization, period end, law, line, status) for lines whose status rests on the account list of their fund code,
    rebuilt from source tables. Lines held for another reason are left out."""
    contested, synthetic = _contested(conn), db.dataset_kind(conn) == "synthetic"
    codes = {r["fund_code"]: r["evidence"] for r in conn.execute("SELECT * FROM fund_code")}
    enacted = {r["law_id"]: r for r in conn.execute("SELECT * FROM enacted_law")}
    listings = {r["fund_code"]: r["evidence"] for r in conn.execute("SELECT * FROM fund_code_listing")}
    accepted = {r["observed"]: r["latest"] for r in conn.execute("""
        SELECT observed, max(id) AS latest FROM revision_event WHERE outcome IN ('inserted','revised')
        GROUP BY observed""")}
    named, opens, reviews, stated, itemized = {}, {}, {}, {}, {}
    for r in conn.execute("SELECT * FROM fund_code_law"):
        named.setdefault(r["fund_code"], []).append(r["law_id"])
    for r in conn.execute("SELECT * FROM fund_code_account"):
        opens.setdefault((r["fund_code"], r["federal_account"]), []).append(r["first_year"] or 0)
    for r in conn.execute("SELECT * FROM law_link_review ORDER BY id"):
        reviews[r["fund_code"], r["law_id"], r["federal_account"]] = r  # The latest decision stands.
    for r in conn.execute("SELECT * FROM award_fund_code"):
        _add(stated, (r["award_id"], r["fund_code"]), r)
    for r in conn.execute("SELECT * FROM award_funding_line WHERE fund_code IS NOT NULL"):
        _add(itemized, (r["award_id"], r["fund_code"]), r)
    for org, end, r in _funding_rows(conn):
        code, account = r["fund_code"], r["federal_account"]
        laws = named.get(code, [])
        award = r["award_id"], code
        if len(laws) != 1 or stated.get(award) != itemized[award]:
            continue
        if (code, account) not in opens:
            yield org, end, None, r, "account_not_listed"
            continue
        if laws[0] not in enacted:
            continue
        law, review = enacted[laws[0]], reviews.get((code, laws[0], account))
        if (review and review["decision"] == "approved" and (synthetic or review["login"]) and review["code_evidence"] == codes[code]
                and review["law_evidence"] == law["evidence"] and not contested & {codes[code], law["evidence"], listings[code]}
                and review["listing_evidence"] == listings[code]
                and review["source_event"] == max(accepted[k] for k in (codes[code], law["evidence"], listings[code]))):
            opened = end >= law["enacted_on"] and r["fiscal_year"] >= min(opens[code, account])
            yield org, end, laws[0], r, "linked" if opened else "outside_period"


def _law_rows(conn):
    """Funding lines tied to one law."""
    return ((org, end, law, r) for org, end, law, r, status in _link_rows(conn) if status == "linked")


def listing_support(conn):
    """{(organization, line): (fund code, whether its newest account list was refused)} for lines whose law link rests on that list."""
    refused = refreshes(conn)
    return {(org, r["id"]): (r["fund_code"], ("fund_code_listing", r["fund_code"]) in refused) for org, _, _, r, _ in _link_rows(conn)}


def support_differences(conn):
    """Lines where the view and this calculation disagree on the account list behind them, or on whether it is an earlier one.
    Also records the views name as support that are not the version in use."""
    sql = {(r["org_id"], r["line_id"]): (r["native_id"], r["refused"]) for r in conn.execute("""SELECT s.*, f.fund_code IS NOT NULL AS refused
        FROM funding_support s LEFT JOIN refused_fund_code f ON f.fund_code=s.native_id WHERE s.role='fund_code_accounts'""")}
    wrong = _unequal(sql, listing_support(conn))
    for view in ("funding_support", "citation_support", "contribution_support"):
        wrong += [(view, r["record_type"], r["native_id"], r["evidence"]) for r in conn.execute(f"""SELECT DISTINCT s.record_type, s.native_id, s.evidence
            FROM {view} s LEFT JOIN provenance p ON p.id=s.evidence AND (p.record_type, p.native_id)=(s.record_type, s.native_id)
            WHERE p.id IS NULL AND s.evidence IS NOT NULL""")]
    return wrong


def law_funding(conn):
    """Obligations in cents by organization, fiscal year, law, code and account."""
    totals = {}
    for org, _, law, r in _law_rows(conn):
        _add(totals, (org, r["fiscal_year"], law, r["fund_code"], r["federal_account"]), r)
    return totals


def law_quarters(conn):
    """Line count and obligations in cents by organization, law and calendar quarter."""
    totals = {}
    for org, end, law, r in _law_rows(conn):
        row = totals.setdefault((org, law, date(end.year, (end.month - 1) // 3 * 3 + 1, 1)), [0, 0])
        row[0] += 1
        row[1] += int(r["obligation"] * 100)
    return {k: tuple(v) for k, v in totals.items()}


def quarter_differences(conn):
    """Quarters where the lines offered as evidence are not the lines this calculation would count."""
    sql = {(r["org_id"], r["law_id"], r["quarter_start"]): (r["lines"], int(r["n"] * 100)) for r in conn.execute(
        """SELECT org_id, law_id, quarter_start, count(*) AS lines, sum(obligation) AS n FROM law_line_standing
           WHERE standing='linked' GROUP BY 1, 2, 3""")}
    return _unequal(sql, law_quarters(conn))


def appropriations(conn):
    """Enacted amounts in cents by organization, fiscal year, paragraph and Treasury account, rebuilt from source tables."""
    contested = _contested(conn)
    texts = {r["law_id"]: r["evidence"] for r in conn.execute("SELECT * FROM law_text")}
    enacted = {r["law_id"]: r["evidence"] for r in conn.execute("SELECT * FROM enacted_law")}
    paragraphs = {(r["law_id"], r["provision_key"]): r for r in conn.execute("SELECT * FROM law_provision")}
    symbols = {r["treasury_account"]: r for r in conn.execute("SELECT * FROM treasury_account")}
    accepted = {r["observed"]: r["latest"] for r in conn.execute("""SELECT observed, max(id) AS latest FROM revision_event
        WHERE outcome IN ('inserted','revised') GROUP BY observed""")}
    reviews = {}
    for r in conn.execute("SELECT * FROM appropriation_review ORDER BY id"):
        reviews[r["law_id"], r["provision_key"], r["treasury_account"]] = r  # The latest decision stands.
    open_years = {}
    for (law, key, symbol), r in reviews.items():
        p, a = paragraphs.get((law, key)), symbols.get(symbol)
        if r["decision"] != "approved" or not p or not a or law not in enacted or p["held"]:
            continue
        pins = texts[law], a["evidence"], enacted[law]
        span = (None, None) if p["no_year"] else (p["first_year"], p["last_year"])
        if (span == (a["first_year"], a["last_year"]) and pins == (r["text_evidence"], r["account_evidence"], r["law_evidence"])
                and not contested & set(pins) and r["source_event"] == max(accepted[e] for e in pins)):
            open_years.setdefault(a["federal_account"], []).append((p, symbol))
    return {(org, year, p["law_id"], p["provision_key"], symbol): int(p["amount"] * 100)
            for org, year, account in {k[:3] for k in funding(conn)} for p, symbol in open_years.get(account, ())
            if p["first_year"] <= year and (p["no_year"] or year <= p["last_year"])}


def appropriation_differences(conn):
    """The same comparison for reviewed appropriation links."""
    keys = "org_id", "fiscal_year", "law_id", "provision_key", "treasury_account"
    sql = {tuple(r[k] for k in keys): int(r["amount"] * 100) for r in conn.execute("SELECT * FROM organization_appropriation")}
    return _unequal(sql, appropriations(conn))


def funding_differences(conn):
    """Organization, fiscal year and account totals where the two calculations disagree."""
    sql = {(r["org_id"], r["fiscal_year"], r["federal_account"]): int(r["n"] * 100) for r in conn.execute(
        "SELECT org_id, fiscal_year, federal_account, sum(obligation) AS n FROM organization_funding GROUP BY 1, 2, 3")}
    return _unequal(sql, funding(conn))


def law_differences(conn):
    """The same comparison for obligations tied to a public law."""
    keys = "org_id", "fiscal_year", "law_id", "fund_code", "federal_account"
    sql = {tuple(r[k] for k in keys): int(r["obligation"] * 100) for r in conn.execute("SELECT * FROM organization_law_funding")}
    return _unequal(sql, law_funding(conn))


def _unequal(sql, other):
    return [(*key, sql.get(key), other.get(key)) for key in sorted(sql.keys() | other.keys()) if sql.get(key) != other.get(key)]


def _reports(conn, contested):
    """The lobbying report in force for each registrant, client and quarter."""
    filings = _frame(conn, """SELECT evidence, filing_uuid, registrant_id, client_id, filing_year, quarter, quarter_end, amendment,
        posted_at, amount_kind, amount FROM lda_filing""")
    lineage = ["registrant_id", "client_id", "filing_year", "quarter"]
    filings["originals"] = (~filings.amendment.astype(bool)).groupby([filings[c] for c in lineage]).transform("sum")
    latest = filings.sort_values(["posted_at", "filing_uuid"]).groupby(lineage, as_index=False).tail(1)
    latest = latest[latest.amendment.astype(bool) | (latest.originals <= 1)]
    return latest[~latest.evidence.isin(contested)]


def _citations(conn):
    """Each usable report that cites an enacted law: organization, law, whole quarters from enactment, and the citation."""
    contested = _contested(conn)
    maps = [m for m in _approvals(conn) if m["scheme"] == "lda_client"]
    enacted = {}
    for r in conn.execute("SELECT * FROM enacted_law"):
        if r["evidence"] not in contested:
            enacted.setdefault(r["bill_id"], []).append(r)
    cited = {}
    for r in conn.execute("SELECT * FROM lda_bill_citation"):
        cited.setdefault(r["filing_uuid"], []).append(r)
    for report in _reports(conn, contested).itertuples():
        day = report.quarter_end
        for m in maps:
            if m["identifier"] != report.client_id or not m["first"] <= day < m["stop"]:
                continue
            for c in cited.get(report.filing_uuid, ()):
                for law in enacted.get(c["bill_id"], ()):
                    on = law["enacted_on"]
                    apart = (day.year * 4 + (day.month - 1) // 3) - (on.year * 4 + (on.month - 1) // 3)  # Whole quarters.
                    yield m["org_id"], law["law_id"], apart, c, day


def citations(conn):
    """Reports citing each enacted law, by organization: before, in and after the quarter of enactment, and those partly assumed."""
    totals = {}
    for org, law, apart, c, _ in _citations(conn):
        row = totals.setdefault((org, law), [0, 0, 0, 0])
        row[0 if apart < 0 else 1 if apart == 0 else 2] += 1
        row[3] += not c["congress_stated"]
    return {k: tuple(v) for k, v in totals.items()}


def citations_by_basis(conn):
    """The same counts split by whether the report stated the Congress, and how many assumptions are doubtful."""
    contested, numbers = _contested(conn), {}
    for r in conn.execute("SELECT bill_id, introduced, evidence FROM legislation"):
        if r["evidence"] not in contested:
            congress, number = r["bill_id"].split("-", 1)
            numbers.setdefault(number, {})[congress] = r["introduced"]
    totals = {}
    for org, law, apart, c, day in _citations(conn):
        row = totals.setdefault((org, law, c["congress_stated"]), [0, 0, 0, 0])
        row[0 if apart < 0 else 1 if apart == 0 else 2] += 1
        congress, number = c["bill_id"].split("-", 1)
        row[3] += not c["congress_stated"] and any(
            introduced > day if other == congress else introduced <= day for other, introduced in numbers.get(number, {}).items())
    return {k: tuple(v) for k, v in totals.items()}


def standings(conn):
    """Reports citing each enacted law by organization, law and standing, and each bill by organization and standing."""
    contested, numbers, laws, bills = _contested(conn), {}, {}, {}
    for r in conn.execute("SELECT bill_id, introduced, evidence FROM legislation"):
        if r["evidence"] not in contested:
            congress, number = r["bill_id"].split("-", 1)
            numbers.setdefault(number, {})[congress] = r["introduced"]

    def standing(c, day):
        congress, number = c["bill_id"].split("-", 1)
        if c["congress_stated"]:
            return "stated"
        return "doubtful" if any(introduced > day if other == congress else introduced <= day
                                 for other, introduced in numbers.get(number, {}).items()) else "assumed"
    for org, law, apart, c, day in _citations(conn):
        row = laws.setdefault((org, law, standing(c, day)), [0, 0, 0])
        row[0 if apart < 0 else 1 if apart == 0 else 2] += 1
    cited = {}
    for r in conn.execute("SELECT * FROM lda_bill_citation"):
        cited.setdefault(r["filing_uuid"], []).append(r)
    maps = [m for m in _approvals(conn) if m["scheme"] == "lda_client"]
    for report in _reports(conn, contested).itertuples():
        for m in maps:
            if m["identifier"] == report.client_id and m["first"] <= report.quarter_end < m["stop"]:
                for c in cited.get(report.filing_uuid, ()):
                    key = m["org_id"], c["bill_id"], standing(c, report.quarter_end)
                    bills[key] = bills.get(key, 0) + 1
    return {k: tuple(v) for k, v in laws.items()}, bills


def standing_differences(conn):
    """Citations that SQL files under another standing than this calculation does."""
    laws, bills = standings(conn)
    sql = {(r["org_id"], r["law_id"], r["standing"]): (r["filings_before"], r["filings_same_quarter"], r["filings_after"])
           for r in conn.execute("SELECT * FROM organization_cited_law_standing")}
    found = {(r["org_id"], r["bill_id"], k): r[k] for r in conn.execute("SELECT * FROM organization_bill_standing") for k in ("stated", "assumed", "doubtful") if r[k]}
    return _unequal(sql, laws) + _unequal(found, bills)


def source_page_differences(conn):
    """Funding lines whose kept source pages do not add up to them, or whose reversals cannot be true.

    Lines without pages were captured before pages were kept. They are counted in `quality_check`, not here."""
    parts, used, wrong = {}, set(), []
    for r in conn.execute("SELECT s.*, g.request, g.public_url FROM funding_line_source s JOIN source_page g ON g.id=s.page_id"):
        parts.setdefault((r["evidence"], r["line_no"]), []).append(r)
        for n in r["positions"]:
            if (r["page_id"], n) in used:
                wrong.append(("row used twice", r["evidence"], r["page_id"], n))
            used.add((r["page_id"], n))
    whole = {k[0] for k in parts}
    for line in conn.execute("SELECT l.*, f.evidence FROM award_funding_line l JOIN award_funding f USING (award_id)"):
        rows, net, down = line["source_rows"], int(line["obligation"] * 100), line["source_reductions"]
        possible = rows is not None and down is not None and int(down * 100) <= min(net, 0) and (rows > 1 or int(down * 100) == min(net, 0))
        if possible != line["reversals_known"]:
            wrong.append(("reversals misread", line["award_id"], line["line_no"]))
        if line["evidence"] not in whole:
            continue
        given = parts.get((line["evidence"], line["line_no"]), [])
        total = sum(len(p["positions"]) for p in given), sum(int(p["obligation"] * 100) for p in given), sum(int(p["reductions"] * 100) for p in given)
        if not given or total != (rows, net, down is not None and int(down * 100)) or any((p["request"] or {}).get("award_id") != line["award_id"] for p in given):
            wrong.append(("pages do not add up", line["award_id"], line["line_no"]))
    return wrong


def refreshes(conn):
    """{(record type, id): (standing, reason, attempts)} for records whose newest reading was refused, worked out without the SQL view."""
    valid, windows, tried = {}, [], {}
    for r in conn.execute("SELECT record_type, native_id, last_seen_at FROM provenance WHERE source='USAspending'"):
        key = r["record_type"], r["native_id"]
        valid[key] = max(valid.get(key, r["last_seen_at"]), r["last_seen_at"])
    for r in conn.execute("SELECT recipient_uei, start_date, end_date, last_seen_at FROM award_window w JOIN provenance p ON p.id=w.evidence"):
        windows.append((r["recipient_uei"], r["start_date"], r["end_date"], r["last_seen_at"]))
    for r in conn.execute("SELECT * FROM withheld_refresh ORDER BY observed_at, id"):
        tried.setdefault((r["record_type"], r["native_id"]), []).append(r)
    result = {}
    for key, attempts in tried.items():
        times = [valid[key]] if key in valid else []
        if key[0] == "award_window":
            uei, first, last = key[1].split(":")
            times += [seen for u, a, b, seen in windows if u == uei and a <= date.fromisoformat(first) and b >= date.fromisoformat(last)]
        since = [a for a in attempts if not times or a["observed_at"] >= max(times)]
        if since:
            result[key] = "earlier_snapshot" if times else "never_loaded", since[-1]["reason"], len(since)
    return result


def refresh_differences(conn):
    """Refused refreshes where the view and this calculation disagree."""
    sql = {(r["record_type"], r["native_id"]): (r["standing"], r["reason"], r["attempts"]) for r in conn.execute("SELECT * FROM refresh_standing")}
    return _unequal(sql, refreshes(conn))


def _year(year):
    return date(year, 1, 1), date(year + 1, 1, 1)


def _days(spans, year):
    """The days of one calendar year inside any of the given (first, stop) spans."""
    first, stop = _year(year)
    return {n for a, b in spans for n in range(max(a, first).toordinal(), min(b, stop).toordinal())}


def _family_rows(conn, contested):
    """{(searched recipient, year): {member: cents}} for listings nothing contradicts."""
    found = {(r["searched_uei"], r["year"]): {} for r in conn.execute("SELECT * FROM recipient_family") if r["evidence"] not in contested}
    for r in conn.execute("SELECT f.searched_uei, f.year, m.* FROM recipient_family_member m JOIN recipient_family f USING (family_id)"):
        if (r["searched_uei"], r["year"]) in found:
            found[r["searched_uei"], r["year"]][r["member_uei"]] = int(r["obligation"] * 100)
    return found


def families(conn):
    """{(organization, searched recipient, year, member): (standing, cents)}, worked out from the review log."""
    synthetic, result = db.dataset_kind(conn) == "synthetic", {}
    held = [m for m in _approvals(conn) if m["scheme"] == "uei"]
    rejected = {(r["identifier"], r["org_id"]) for r in conn.execute("SELECT * FROM mapping_review WHERE scheme='uei' AND decision='rejected'")
                if synthetic or r["login"]}
    for (searched, year), members in _family_rows(conn, _contested(conn)).items():
        first, stop = _year(year)
        spans = {}
        for m in held:
            if m["first"] < stop and m["stop"] > first:
                spans.setdefault(m["identifier"], {}).setdefault(m["org_id"], []).append((m["first"], m["stop"]))
        for org in spans.get(searched, ()):
            for member, cents in members.items():
                owners = spans.get(member, {})
                standing = ("counted" if len(_days(owners[org], year)) == (stop - first).days else "part_year") if org in owners else (
                    "elsewhere" if owners else "rejected" if (member, org) in rejected else "undecided")
                result[org, searched, year, member] = standing, cents
    return result


def family_differences(conn):
    """Family members whose standing or amount differs between the view and the review log."""
    sql = {(r["org_id"], r["searched_uei"], r["year"], r["member_uei"]): (r["standing"], int(r["obligation"] * 100))
           for r in conn.execute("SELECT * FROM family_standing")}
    return _unequal(sql, families(conn))


def recipient_years(conn):
    """{(organization, recipient, year): (status, loaded cents, stated cents, days covered)}, without the SQL views."""
    contested, held = _contested(conn), {}
    for m in _approvals(conn):
        if m["scheme"] == "uei":
            held.setdefault((m["org_id"], m["identifier"]), []).append((m["first"], m["stop"]))
    windows, loaded = {}, {}
    for r in conn.execute("SELECT recipient_uei, start_date, end_date, evidence FROM award_window"):
        if r["evidence"] not in contested:
            windows.setdefault(r["recipient_uei"], []).append((r["start_date"], r["end_date"] + timedelta(days=1)))
    for a in _actions(conn, contested).to_dict("records"):
        loaded.setdefault((a["recipient_uei"], a["action_date"].year), []).append((a["action_date"], int(a["obligation"] * 100)))
    empty = {(r["searched_uei"], r["year"]) for r in conn.execute(
        "SELECT searched_uei, year FROM recipient_family WHERE source_rows=0 AND stated_total=0")}
    stated = {k: 0 if k in empty else members.get(k[0]) for k, members in _family_rows(conn, contested).items()}
    result = {}
    for (org, uei), spans in held.items():
        for year in (2023, 2024, 2025):
            approved = _days(spans, year)
            if not approved:
                continue
            whole = (_year(year)[1] - _year(year)[0]).days
            covered = _days(windows.get(uei, ()), year)
            cents = sum(c for day, c in loaded.get((uei, year), ()) if day.toordinal() in approved)
            total = stated.get((uei, year)) if len(approved) == whole else None
            status = ("part_year" if len(approved) < whole else "no_total" if total is None else "incomplete" if len(covered) < whole
                      else "matches" if abs(cents - total) <= 1 else "differs")
            result[org, uei, year] = status, cents, total, len(covered & approved)
    return result


def recipient_year_differences(conn):
    """Recipient-years where the view and this calculation disagree. A difference from the source's own total is
    not one of them: `quality_check` counts those, because the source can change between two captures."""
    sql = {(r["org_id"], r["uei"], r["year"]): (r["status"], int(r["loaded"] * 100), None if r["stated"] is None else int(r["stated"] * 100), r["days_covered"])
           for r in conn.execute("SELECT * FROM recipient_year_check")}
    return _unequal(sql, recipient_years(conn))


def related(conn):
    """Laws reached only through a related bill: organization, cited bill, related bill, law, and whether the law holds its text."""
    contested = _contested(conn)
    clients = {(m["org_id"], m["identifier"], m["first"], m["stop"]) for m in _approvals(conn) if m["scheme"] == "lda_client"}
    cited = {}
    for r in conn.execute("SELECT * FROM lda_bill_citation"):
        cited.setdefault(r["filing_uuid"], set()).add(r["bill_id"])
    made = {}
    for r in conn.execute("SELECT * FROM enacted_law"):
        if r["evidence"] not in contested:
            made.setdefault(r["bill_id"], []).append(r["law_id"])
    lists = {r["bill_id"] for r in conn.execute("SELECT * FROM bill_relation_list") if r["evidence"] not in contested}
    listed = {}
    for r in conn.execute("SELECT * FROM bill_relation"):
        listed.setdefault(r["bill_id"], []).append(r)
    found = {}
    for report in _reports(conn, contested).itertuples():
        for org, client, first, stop in clients:
            if client == report.client_id and first <= report.quarter_end < stop:
                for bill in cited.get(report.filing_uuid, set()) & lists - made.keys():
                    for r in listed.get(bill, ()):
                        for law in made.get(r["related_bill_id"], ()):
                            key = org, bill, r["related_bill_id"], law
                            found[key] = found.get(key, False) or (r["relationship"], r["identified_by"]) == ("Contained in public law", "CRS")
    return found


def related_differences(conn):
    sql = {(r["org_id"], r["bill_id"], r["related_bill_id"], r["law_id"]): r["text_in_law"] for r in conn.execute("SELECT * FROM related_law")}
    return _unequal(sql, related(conn))


def citation_differences(conn):
    """Organization and law pairs where the SQL view counts different reports."""
    sql = {(r["org_id"], r["law_id"]): (r["filings_before"], r["filings_same_quarter"], r["filings_after"], r["inferred_filings"])
           for r in conn.execute("SELECT * FROM organization_cited_law")}
    basis = {(r["org_id"], r["law_id"], r["congress_stated"]): (r["filings_before"], r["filings_same_quarter"], r["filings_after"], r["ambiguous_filings"])
             for r in conn.execute("SELECT * FROM organization_cited_law_basis")}
    return _unequal(sql, citations(conn)) + _unequal(basis, citations_by_basis(conn))


def panel(conn):
    """Organization-year totals in cents, rebuilt from source tables without the reporting views."""
    maps = pd.DataFrame(_approvals(conn), columns=["scheme", "identifier", "org_id", "first", "stop"])

    def attach(facts, scheme, key, when):
        joined = facts.merge(maps[maps.scheme == scheme], left_on=key, right_on="identifier")
        joined = joined[(joined[when] >= joined["first"]) & (joined[when] < joined["stop"])]
        return joined.assign(year=joined[when].map(lambda d: d.year))

    contested = _contested(conn)
    actions = _actions(conn, contested)
    actions = attach(actions, "uei", "recipient_uei", "action_date").assign(measure="obligations", value=lambda d: _cents(d.obligation))

    latest = _reports(conn, contested)
    latest = latest[latest.amount.notna()]
    lobbying = attach(latest, "lda_client", "client_id", "quarter_end")
    lobbying = lobbying.assign(value=_cents(lobbying.amount), measure=lobbying.amount_kind.map(
        {"in_house_expense": "lobbying", "outside_income": "outside_income"}))

    giving = _frame(conn, "SELECT evidence, committee_id, file_number, paid_on, amount, memo FROM fec_disbursement")
    keys = ["committee_id", "file_number"]
    held = set(map(tuple, giving[giving.evidence.isin(contested)][keys].values))
    current = _current_reports(conn, contested, held)
    giving = giving[~giving.memo.astype(bool)].merge(current, on=keys, validate="many_to_one")
    itemized = giving.groupby(keys)["amount"].transform("sum")
    giving = giving[itemized == giving.contributions_reported]
    giving = attach(giving, "fec_committee", "committee_id", "paid_on").assign(measure="contributions", value=lambda d: _cents(d.amount))

    rows = pd.concat([d[["org_id", "year", "measure", "value"]] for d in (actions, lobbying, giving)])
    rows = rows[rows.year.between(2023, 2025)]
    return rows.groupby(["org_id", "year", "measure"]).value.sum().unstack().reindex(columns=MEASURES)


def differences(conn):
    """Organization-year measures where pandas and SQL disagree. Empty means reconciled."""
    sql = _frame(conn, "SELECT org_id, year, obligations, lobbying, outside_income, contributions FROM organization_year")
    left = sql.melt(["org_id", "year"], MEASURES, "measure", "sql").dropna()
    left["sql"] = _cents(left["sql"])
    right = panel(conn).stack().dropna().rename("pandas").reset_index()
    both = left.merge(right, how="outer", on=["org_id", "year", "measure"])
    return both[both["sql"].isna() | both["pandas"].isna() | (both["sql"] != both["pandas"])]


def export(conn, directory):
    """Write the panel with a manifest that identifies the exact data and schema behind it."""
    directory = Path(directory).resolve()
    if directory.is_relative_to(db.SQL.parent):
        raise ValueError("Export outside the repository")
    if len(differences(conn)) or funding_differences(conn) or law_differences(conn) or appropriation_differences(conn) \
            or approval_differences(conn) or citation_differences(conn) or quarter_differences(conn) or related_differences(conn) \
            or standing_differences(conn) or source_page_differences(conn) or control_differences(conn) or refresh_differences(conn) or support_differences(conn):
        raise ValueError("SQL and pandas totals disagree; nothing exported")
    kind = db.dataset_kind(conn)
    data = _frame(conn, "SELECT * FROM organization_year ORDER BY org_id, year")
    data.insert(0, "dataset", kind)
    body = data.to_csv(index=False, lineterminator="\n")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    name = f"fiscaliq-{kind}-organization-year"
    manifest = dict(dataset=kind, exported_at=datetime.now(timezone.utc).isoformat(), rows=len(data),
                    csv_sha256=sha256(body.encode()).hexdigest(),
                    migrations={r["name"]: r["sha256"] for r in conn.execute("SELECT name, sha256 FROM schema_migration ORDER BY name")},
                    runs=[r["capture_sha256"] for r in conn.execute("SELECT capture_sha256 FROM ingest_run WHERE status='succeeded' ORDER BY id")],
                    approvals=[r["review_id"] for r in conn.execute("SELECT review_id FROM approved_mapping ORDER BY review_id")],
                    law_reviews=[r["id"] for r in conn.execute("SELECT id FROM law_link_review ORDER BY id")],
                    appropriation_reviews=[r["id"] for r in conn.execute("SELECT id FROM appropriation_review ORDER BY id")],
                    resolutions=[r["id"] for r in conn.execute("SELECT id FROM contested_resolution ORDER BY id")])
    (directory / f"{name}.csv").write_text(body, encoding="utf-8")
    (directory / f"{name}.manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return directory / f"{name}.csv"
