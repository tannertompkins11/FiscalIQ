"""Bill identity, status and committee referrals from Congress.gov."""
import re

from .transport import Capture, SourceError, require, text

BASE = "https://api.congress.gov/v3/bill/"
BILL_ID = re.compile(r"(1\d\d)-(hr|s|hjres|sjres|hconres|sconres|hres|sres)-([1-9]\d{0,4})")


BECAME_LAW = re.compile(r"Became Public Law No: (\d{2,3}-\d+)\.?")
RELATED_PAGE = 250
RELATED_PAGES = 8


def capture_related(bill_ids, transport):
    """Bills that Congress.gov lists as related, with who identified each relationship.

    The stated count is often higher than the number of bills actually listed, on every page size. Both
    are kept, so a short list is visible and is never taken as proof that no other related bill exists."""
    bill_ids = sorted(set(bill_ids))
    require(0 < len(bill_ids) <= 100, "Request between 1 and 100 bills")
    out = Capture("Congress", dict(related_to=bill_ids), transport)
    for bill_id in bill_ids:
        match = BILL_ID.fullmatch(bill_id)
        require(match, "Invalid bill ID")
        found, first, count = {}, None, None
        for number in range(RELATED_PAGES):
            body, page = out.get(BASE + "/".join(match.groups()) + "/relatedbills",
                                 dict(format="json", limit=RELATED_PAGE, offset=number * RELATED_PAGE))
            meta = body["pagination"]
            require(type(meta["count"]) is int and count in (None, meta["count"]), "Result count changed during paging")
            first, count = page if first is None else first, meta["count"]
            for row in body["relatedBills"]:
                other = f"{row['congress']}-{text(row['type']).lower()}-{row['number']}"
                require(BILL_ID.fullmatch(other), "Unexpected related bill")
                require(row["relationshipDetails"], "Related bill has no stated relationship")
                if other == bill_id:
                    out.skip("related_to_itself")
                    continue
                law = BECAME_LAW.fullmatch(" ".join(((row.get("latestAction") or {}).get("text") or "").split()))
                for detail in row["relationshipDetails"]:
                    key = other, text(detail["type"]), text(detail["identifiedBy"])
                    found[key] = dict(related_bill_id=other, relationship=key[1], identified_by=key[2], listed_law_id=law and law[1])
            if not meta.get("next"):
                break
        else:
            raise SourceError("Page budget exceeded")
        listed = len({key[0] for key in found})
        require(listed <= count and (listed > 0 or count == 0), "Related bills are missing or exceed the stated count")
        out.add("bill_relations", bill_id, first, dict(bill_id=bill_id, stated_count=count, relations=[found[k] for k in sorted(found)]))
    return out.result()


def capture(bill_ids, transport):
    bill_ids = sorted(set(bill_ids))
    require(0 < len(bill_ids) <= 100, "Request between 1 and 100 bills")
    out = Capture("Congress", dict(bills=bill_ids), transport)
    for bill_id in bill_ids:
        match = BILL_ID.fullmatch(bill_id)
        require(match, "Invalid bill ID")
        url = BASE + "/".join(match.groups())
        try:
            body, page = out.get(url, dict(format="json"))
        except SourceError as exc:
            if not str(exc).endswith("HTTP 404"):
                raise
            out.skip("bill_not_found")  # A mistyped or wrongly assumed number must not block the others.
            continue
        bill = body["bill"]
        require((str(bill["congress"]), bill["type"].lower(), str(bill["number"])) == match.groups(),
                "Unexpected bill")
        listing, _ = out.get(url + "/committees", dict(format="json", limit=250))
        committees = {c["systemCode"]: dict(system_code=text(c["systemCode"]), name=text(c["name"]),
                                            chamber=text(c["chamber"])) for c in listing["committees"]}
        # Introduced and enacted are different claims; law_number is set only for enacted bills.
        laws = [f"{law['type']} {law['number']}" for law in bill.get("laws") or []]
        latest = bill.get("latestAction") or {}
        out.add("bill", bill_id, page, dict(
            bill_id=bill_id, title=text(bill["title"]), introduced=text(bill["introducedDate"]),
            policy_area=(bill.get("policyArea") or {}).get("name"), law_number=laws[0] if laws else None,
            latest_action_on=latest.get("actionDate"), latest_action=latest.get("text"),
            committees=sorted(committees.values(), key=lambda c: c["system_code"])),
            version=bill.get("updateDateIncludingText") or bill.get("updateDate"))
    require(out.records, "No requested bill was found")
    return out.result()
