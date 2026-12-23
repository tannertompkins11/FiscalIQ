"""Generate deterministic test fixtures only. All dollar amounts in whole USD."""
from pathlib import Path
import json

ORGS = [
    ("Meridian Vale", "Defense", "Facilities renewal", "Federal facilities", 483, 14, 15),
    ("Arcwell Union", "Healthcare", "Health access", "Community care", 386, 23, 18),
    ("Lattice Orchard", "Technology", "Digital services", "Digital procurement", 309, 11, 32),
    ("Solara Ridge", "Energy", "Grid resilience", "Infrastructure grants", 244, 16, 24),
    ("Everfield North", "Defense", "Administrative services", "Public procurement", 207, 8, 9),
    ("Juniper Delta", "Healthcare", "Care networks", "Insurance access", 177, 13, 16),
    ("Cobalt Strand", "Technology", "Data services", "Data standards", 126, 6, 10),
    ("Crest Bay", "Energy", "Building efficiency", "Energy standards", 91, 7, 5),
]


def generate():
    for i, (name, sector, program, topic, base, expense, pac) in enumerate(ORGS, 1):
        for j, year in enumerate((2023, 2024, 2025)):
            key = f"SIM-{year}-{i:02}"
            yield dict(id=key, synthetic=True, year=year, org=name, sector=sector,
                       program=program, topic=topic, bill=f"SIM BILL {year}-{i}",
                       committee=name + " PAC", recipient=f"Demo committee {i:02}",
                       obligations=(base + (j-2)*(39-6*i))*1000000,
                       lobbying=(expense+j*(i%3-1))*100000,
                       contributions=(pac+j*(i%4-2))*5000,
                       confidence="Medium" if i%3 else "Low")


def validate(rows):
    ids = set()
    for row in rows:
        if row["synthetic"] is not True or row["id"] in ids or row["year"] not in range(2023, 2026):
            raise ValueError("Unexpected source, duplicate or year")
        ids.add(row["id"])
        for metric in ("obligations", "lobbying", "contributions"):
            if type(row[metric]) is not int:
                raise TypeError("Expected integer USD")
    return rows


if __name__ == "__main__":
    Path(__file__).with_name("demo.json").write_text(
        json.dumps(validate(list(generate())), indent=2)+"\n", encoding="utf-8")
