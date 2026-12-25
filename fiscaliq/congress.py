"""Bill identity, status and committee referrals from Congress.gov."""
import re

from .transport import Capture, require, text

BASE = "https://api.congress.gov/v3/bill/"
BILL_ID = re.compile(r"(1\d\d)-(hr|s|hjres|sjres|hconres|sconres|hres|sres)-([1-9]\d{0,4})")


def capture(bill_ids, transport):
    bill_ids = sorted(set(bill_ids))
    require(0 < len(bill_ids) <= 100, "Request between 1 and 100 bills")
    out = Capture("Congress", dict(bills=bill_ids), transport)
    for bill_id in bill_ids:
        match = BILL_ID.fullmatch(bill_id)
        require(match, "Invalid bill ID")
        url = BASE + "/".join(match.groups())
        body, page = out.get(url, dict(format="json"))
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
    return out.result()
