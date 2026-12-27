"""Authenticated reviewers, and settling records whose source gave contents that nothing can order.

PostgreSQL authenticates the login; the database stamps it on each decision. A reviewer can add decisions
and read everything, but cannot load records or change a table. The operator loads and applies.
"""
from psycopg import sql

from . import ingest
from .entities import AUTOMATED, _reviewer
from .records import TYPES
from .transport import require

DECISIONS = ("mapping_review", "law_link_review", "appropriation_review", "contested_resolution")


def enroll(conn, name, login, role="reviewer"):
    """Tie a person to an existing database login. Run again after an upgrade to refresh its rights."""
    name = " ".join(name.split())
    require(" " in name and not AUTOMATED.search(name), "Reviews need the full name of a person")
    conn.execute("""INSERT INTO reviewer(name, role, login) VALUES (%s,%s,%s)
        ON CONFLICT (name) DO UPDATE SET login=excluded.login""", (name, role, login))
    who = sql.Identifier(login)
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(who))
    conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(who))
    for table in DECISIONS:
        conn.execute(sql.SQL("GRANT INSERT ON {} TO {}").format(sql.Identifier(table), who))


def contested(conn):
    """Each contested record with its competing contents and only the fields that differ."""
    found = {}
    for row in conn.execute("""SELECT c.previous, c.basis, c.order_at, p.id, p.record_type, p.native_id, p.revision, p.projection,
              p.public_url, p.id = c.previous AS accepted
            FROM (SELECT DISTINCT previous, observed, basis, order_at FROM open_conflict) c
            JOIN provenance p ON p.id IN (c.previous, c.observed) ORDER BY c.previous, p.id"""):
        item = found.setdefault(row["previous"], dict(accepted=row["previous"], record_type=row["record_type"], native_id=row["native_id"],
                                                      basis=row["basis"], order_at=row["order_at"], contents={}))
        item["contents"][row["id"]] = row
    for item in found.values():
        shown = [c["projection"] for c in item["contents"].values()]
        fields = sorted(k for k in set().union(*shown) if any(p.get(k) != shown[0].get(k) for p in shown))
        item["contents"] = [dict(id=c["id"], revision=c["revision"], accepted=c["accepted"], public_url=c["public_url"],
                                 differs={k: c["projection"].get(k) for k in fields}) for c in item["contents"].values()]
    return list(found.values())


def resolve(conn, *, record_type, native_id, keep, reviewer, evidence_url, rationale, seen=None):
    """Choose one content. `keep` is its revision hash or a unique start of it.

    `seen` lists the revisions the reviewer compared. A content that arrived since then stops the decision."""
    item = next((c for c in contested(conn) if (c["record_type"], c["native_id"]) == (record_type, native_id)), None)
    require(item, "This record is not contested")
    require(seen is not None and set(seen) == {c["revision"] for c in item["contents"]}, "Source changed. Compare the contents again")
    kept = [c["id"] for c in item["contents"] if len(keep) >= 8 and c["revision"].startswith(keep)]
    require(len(kept) == 1, "Name one of the competing revisions")
    return conn.execute("""INSERT INTO contested_resolution(accepted, kept, rejected, basis, order_at, evidence_url, rationale, reviewer_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                        (item["accepted"], kept[0], [c["id"] for c in item["contents"] if c["id"] != kept[0]], item["basis"],
                         item["order_at"], evidence_url, rationale, _reviewer(conn, reviewer, "reviewer"))).fetchone()["id"]


def apply(conn):
    """Load the contents that reviewers chose over the accepted ones. Run by the operator, not a reviewer."""
    done = 0
    pending = """SELECT r.id, r.kept, r.accepted, r.rejected, r.basis, r.order_at, p.source, p.record_type, p.native_id, p.projection, p.run_id
        FROM contested_resolution r JOIN provenance p ON p.id = r.kept
        WHERE r.kept <> r.accepted AND NOT EXISTS (SELECT 1 FROM revision_event e WHERE e.resolution_id = r.id) ORDER BY r.id"""
    sources = sorted({r["source"] for r in conn.execute(pending)})
    for source in sources:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("fiscaliq.ingest." + source,))
    for r in conn.execute(pending).fetchall():
        if r["source"] not in sources:
            continue  # Decided after the locks were taken. The next run applies it.
        # Skip a decision that newer evidence has overtaken, including an alternative the reviewer never saw.
        still = {(c["observed"], c["basis"], c["order_at"]) for c in conn.execute(
            "SELECT observed, basis, order_at FROM open_conflict WHERE previous = %s", (r["accepted"],))}
        alternatives = {r["kept"], *r["rejected"]} - {r["accepted"]}
        _, model, table, key, _ = TYPES[r["record_type"]]
        current = conn.execute(sql.SQL("SELECT evidence FROM {} WHERE {} = %s FOR UPDATE").format(
            sql.Identifier(table), sql.Identifier(key)), (r["native_id"],)).fetchone()
        if current["evidence"] != r["accepted"] or still != {(a, r["basis"], r["order_at"]) for a in alternatives}:
            continue
        conn.execute("""INSERT INTO revision_event(run_id, previous, observed, outcome, basis, source_version, seen_at, resolution_id)
            SELECT %s, %s, id, 'revised', 'review', source_version, last_seen_at, %s FROM provenance WHERE id=%s""",
                     (r["run_id"], r["accepted"], r["id"], r["kept"]))
        ingest._write(conn, r["record_type"], r["native_id"], model.model_validate(r["projection"]), r["kept"])
        done += 1
    return done
