"""Offline contracts for adapters. Accept only pre-projected rows, never raw donor records."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Iterable, Protocol, Mapping


class Source(str, Enum):
    LDA = "https://lda.gov/api/"
    FEC = "https://api.open.fec.gov/developers/"
    CONGRESS = "https://api.congress.gov/"
    SPENDING = "https://api.usaspending.gov/"


# Logical fields after source-specific projection. These are not wire field names.
FIELDS = {
    Source.LDA: {"client_id", "topic", "expenses"},
    Source.FEC: {"pac_id", "recipient_committee_id", "contribution"},
    Source.CONGRESS: {"bill_id", "title"},
    Source.SPENDING: {"award_id", "recipient_uei", "obligation"},
}


class Projector(Protocol):
    def rows(self, source: Source, year: int) -> Iterable[Mapping[str, str]]: ...


@dataclass(frozen=True)
class Record:
    source: Source
    source_id: str
    event_date: date
    fields: tuple[tuple[str, str], ...]


def collect(adapter: Projector, source: Source, year: int) -> list[Record]:
    """Validate the whole batch, rejecting unknown fields and unresolved revisions."""
    if year not in (2023, 2024, 2025):
        raise ValueError("Outside pilot")
    result = {}
    for row in adapter.rows(source, year):
        if set(row) != FIELDS[source] | {"source_id", "date"}:
            raise ValueError("Unexpected fields")
        if any(not isinstance(v, str) or not v.strip() for v in row.values()):
            raise ValueError("Missing required value")
        when = date.fromisoformat(row["date"])
        if when.year != year:
            raise ValueError("Cross-year record")
        for field in {"expenses", "contribution", "obligation"} & row.keys():
            try:
                amount = Decimal(row[field])
                if not amount.is_finite() or abs(amount) >= 10**16 or amount != amount.quantize(Decimal("0.01")):
                    raise ValueError("Invalid amount")
            except InvalidOperation as exc:
                raise ValueError("Invalid amount") from exc
        rec = Record(source, row["source_id"], when,
                     tuple(sorted((k, row[k]) for k in FIELDS[source])))
        if result.setdefault(rec.source_id, rec) != rec:
            raise ValueError("Conflicting revisions")
    return list(result.values())
