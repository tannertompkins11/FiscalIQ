"""Small civilian contract sample. Only write unapproved candidates outside the repo."""
import argparse
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.request import Request, urlopen

from connectors import Source, collect

BASE = Source.SPENDING.value + "api/v2/"
SEARCH = BASE + "search/spending_by_transaction/"
HISTORY = BASE + "transactions/"
AGENCY = "Department of Education"
LIMIT = 100
MAX_PAGES = 5
MAX_BYTES = 4_000_000
CATEGORIES = {"Nonprofit Organization", "Limited Liability Corporation",
              "Corporate Entity Tax Exempt", "Corporate Entity Not Tax Exempt"}


def fetch(url, body):
    data = None if body is None else json.dumps(body).encode()
    req = Request(url, data=data, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=30) as response:
        if response.status != 200 or response.url != url:
            raise ValueError("Unexpected response")
        return response.read(MAX_BYTES + 1)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def dollars(amount):
    require(re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,2})?", str(amount)), "Invalid amount")
    return format(Decimal(amount), ".2f")


class Audit:
    def __init__(self, transport):
        self.transport = transport
        self.pages = []

    def read(self, url, body=None):
        raw = self.transport(url, body)
        require(len(raw) <= MAX_BYTES, "Response too large")
        page = json.loads(raw, parse_float=Decimal)
        require(isinstance(page, dict), "Expected a response object")
        self.pages.append(dict(public_url=url, request=body,
                               retrieved_at=datetime.now(timezone.utc).isoformat(),
                               payload_sha256=sha256(raw).hexdigest()))
        return page

    def rows(self, url, params):
        for number in range(1, MAX_PAGES + 1):
            page = self.read(url, dict(params, limit=LIMIT, page=number))
            meta, rows = page["page_metadata"], page["results"]
            require(meta["page"] == number and isinstance(rows, list) and len(rows) <= LIMIT,
                    "Invalid page")
            more = meta["hasNext"]
            require(type(more) is bool and meta["next"] == (number + 1 if more else None),
                    "Inconsistent continuation")
            require(not more or rows, "Empty intermediate page")
            for row in rows:
                yield row, len(self.pages) - 1
            if not more:
                return
        raise ValueError("Page budget exceeded")


def capture(day, transport=fetch):
    """Fail the whole sample if any selected action cannot be reconciled."""
    require(day.year in (2023, 2024, 2025), "Outside pilot")
    stamp = day.isoformat()
    audit = Audit(transport)
    query = dict(filters=dict(time_period=[dict(start_date=stamp, end_date=stamp)],
                              agencies=[dict(type="awarding", tier="toptier", name=AGENCY)],
                              award_type_codes=list("ABCD")),
                 fields=["Action Date", "Transaction Amount", "Recipient UEI", "Mod",
                         "Awarding Agency"], sort="Transaction Amount", order="desc")
    hits = list(audit.rows(SEARCH, query))
    require(len(hits) <= 20, "Use a smaller sample")
    candidates = {}
    awards = {}
    for hit, search_page in hits:
        award, uei = hit["generated_internal_id"], hit["Recipient UEI"]
        require(re.fullmatch(r"CONT_AWD_[A-Za-z0-9_.-]+", award), "Unexpected award")
        require(re.fullmatch(r"[A-Z0-9]{12}", uei), "Missing or invalid UEI")
        require(hit["Action Date"] == stamp and hit["Awarding Agency"] == AGENCY,
                "Unexpected search scope")
        amount = dollars(hit["Transaction Amount"])
        mod = hit["Mod"]
        require(isinstance(mod, str) and mod.strip(), "Missing modification")
        if award not in awards:
            recipient = audit.read(BASE + "awards/" + award + "/")["recipient"]
            require(CATEGORIES.intersection(recipient["business_categories"]),
                    "Organization status unresolved")
            evidence = len(audit.pages) - 1
            history = list(audit.rows(HISTORY, dict(award_id=award, sort="action_date",
                                                    order="desc")))
            awards[award] = recipient["recipient_uei"], evidence, history
        verified, award_page, history = awards[award]
        require(verified == uei, "Award recipient mismatch")
        matches = [(action["id"], page) for action, page in history
                   if action["action_date"] == stamp and action["modification_number"] == mod
                   and action["type"] in ("A", "B", "C", "D")
                   and dollars(action["federal_action_obligation"]) == amount]
        require(len(matches) == 1, "Missing or ambiguous transaction")
        key, history_page = matches[0]
        require(isinstance(key, str) and key.startswith("CONT_TX_"), "Invalid transaction ID")
        require(key not in candidates, "Repeated transaction")
        candidates[key] = dict(source_id=key, date=stamp, award_id=award, obligation=amount,
                               recipient_uei=uei, modification=mod, search_page=search_page,
                               award_page=award_page, history_page=history_page)
    return dict(status="unreviewed", day=stamp, pages=audit.pages,
                candidates=list(candidates.values()))


@dataclass(frozen=True)
class Review:
    uei: str
    org_id: str
    evidence_id: int
    valid_from: date
    valid_to: date
    reviewer: str
    approved: bool = False


class Reviewed:
    """Project a trusted in-memory capture only after separate human review."""

    def __init__(self, sample, reviews):
        self.sample = sample
        self.reviews = tuple(reviews)

    def rows(self, source, year):
        require(source == Source.SPENDING, "Wrong source")
        require(self.sample["status"] == "unreviewed", "Expected a candidate capture")
        day = date.fromisoformat(self.sample["day"])
        require(day.year == year, "Wrong sample year")
        for item in self.sample["candidates"]:
            require(item["date"] == day.isoformat(), "Wrong action date")
            self.mapping(item["recipient_uei"], day)
            yield {k: item[k] for k in ("source_id", "date", "recipient_uei",
                                         "award_id", "obligation")}

    def mapping(self, uei, day):
        valid = [r for r in self.reviews if r.uei == uei and r.valid_from <= day <= r.valid_to]
        require(len(valid) == 1, "Missing or ambiguous review")
        review = valid[0]
        require(review.approved is True and review.org_id.strip()
                and isinstance(review.reviewer, str) and review.reviewer.strip()
                and type(review.evidence_id) is int and review.evidence_id > 0,
                "Approval and evidence required")
        return review

    def stage(self, year):
        rows = collect(self, Source.SPENDING, year)
        items = self.sample["candidates"]
        require(len(rows) == len(items), "Repeated transaction")
        staged = []
        for record, item in zip(rows, items, strict=True):
            fields = dict(record.fields)
            review = self.mapping(fields["recipient_uei"], record.event_date)
            page = self.sample["pages"][item["history_page"]]
            revision = sha256(json.dumps(fields | {"date": item["date"]},
                                         sort_keys=True).encode()).hexdigest()
            provenance = dict(source="USAspending", native_id=record.source_id,
                              revision=revision, public_url=page["public_url"],
                              retrieved_at=page["retrieved_at"], payload_sha256=page["payload_sha256"])
            action = dict(transaction_id=record.source_id, award_id=fields["award_id"],
                          org_id=review.org_id, action_date=item["date"],
                          obligation=fields["obligation"])
            staged.append(dict(provenance=provenance, contract_action=action,
                               review_evidence=review.evidence_id, reviewer=review.reviewer))
        return staged


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    dest = args.directory.resolve()
    require(not dest.is_relative_to(Path(__file__).resolve().parent), "Use a private directory")
    sample = capture(args.day)
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (dest / f"{args.day}.staging.json").open("x", encoding="utf-8") as out:
        json.dump(sample, out, indent=2)
    print(len(sample["candidates"]), "unreviewed candidates")
