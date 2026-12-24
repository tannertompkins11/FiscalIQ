"""Independent pandas recomputation of the SQL totals, and a reproducible analytic export."""
from datetime import datetime, timezone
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


def panel(conn):
    """Organization-year totals in cents, rebuilt from source tables without the reporting views."""
    maps = _frame(conn, """SELECT scheme, identifier, org_id, lower(period) AS first,
        coalesce(upper(period), date '9999-01-01') AS stop FROM approved_mapping""")

    def attach(facts, scheme, key, when):
        joined = facts.merge(maps[maps.scheme == scheme], left_on=key, right_on="identifier")
        joined = joined[(joined[when] >= joined["first"]) & (joined[when] < joined["stop"])]
        return joined.assign(year=joined[when].map(lambda d: d.year))

    actions = _frame(conn, "SELECT recipient_uei, action_date, obligation FROM award_action")
    actions = attach(actions, "uei", "recipient_uei", "action_date").assign(measure="obligations", value=lambda d: _cents(d.obligation))

    filings = _frame(conn, """SELECT filing_uuid, registrant_id, client_id, filing_year, quarter, quarter_end, amendment,
        posted_at, amount_kind, amount FROM lda_filing""")
    lineage = ["registrant_id", "client_id", "filing_year", "quarter"]
    filings["originals"] = (~filings.amendment.astype(bool)).groupby([filings[c] for c in lineage]).transform("sum")
    latest = filings.sort_values(["posted_at", "filing_uuid"]).groupby(lineage, as_index=False).tail(1)
    latest = latest[(latest.amendment.astype(bool) | (latest.originals <= 1)) & latest.amount.notna()]
    lobbying = attach(latest, "lda_client", "client_id", "quarter_end")
    lobbying = lobbying.assign(value=_cents(lobbying.amount), measure=lobbying.amount_kind.map(
        {"in_house_expense": "lobbying", "outside_income": "outside_income"}))

    giving = _frame(conn, "SELECT committee_id, file_number, paid_on, amount, memo FROM fec_disbursement")
    current = _frame(conn, "SELECT committee_id, file_number, contributions_reported FROM fec_report WHERE most_recent")
    keys = ["committee_id", "file_number"]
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
    right = panel(conn).stack().rename("pandas").reset_index()
    both = left.merge(right, how="outer", on=["org_id", "year", "measure"])
    return both[both["sql"].isna() | both["pandas"].isna() | (both["sql"] != both["pandas"])]


def export(conn, directory):
    """Write the panel with a manifest that identifies the exact data and schema behind it."""
    directory = Path(directory).resolve()
    if directory.is_relative_to(db.SQL.parent):
        raise ValueError("Export outside the repository")
    if len(differences(conn)):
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
                    approvals=[r["review_id"] for r in conn.execute("SELECT review_id FROM approved_mapping ORDER BY review_id")])
    (directory / f"{name}.csv").write_text(body, encoding="utf-8")
    (directory / f"{name}.manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return directory / f"{name}.csv"
