"""Transactional loading of captures. A batch is applied whole or not at all."""
from datetime import datetime
from hashlib import sha256
import json

from psycopg import sql
from psycopg.types.json import Jsonb

from . import db, spending
from .records import CHILDREN, SOURCE_ORDER, TYPES, LineSource, revision
from .transport import require

FUNDING_PATH = "/api/v2/awards/funding/"
COUNTS = {"inserted": 0, "revised": 0, "unchanged": 0, "stale": 0, "conflict": 0}


def from_usaspending(sample):
    """Adapt a candidate file written by usaspending.py. Mapping reviews live in the database."""
    require(sample["status"] == "unreviewed", "Expected a candidate capture")
    records = []
    for item in sample["candidates"]:
        agency = sample["pages"][item["search_page"]]["request"]["filters"]["agencies"][0]["name"]
        records.append(dict(type="award_action", native_id=item["source_id"], page=item["history_page"],
                            fields=dict(transaction_id=item["source_id"], award_id=item["award_id"],
                                        recipient_uei=item["recipient_uei"], awarding_agency=agency,
                                        action_date=item["date"], modification=item["modification"],
                                        obligation=item["obligation"])))
    return dict(status="unreviewed", source="USAspending", scope=dict(day=sample["day"]),
                pages=sample["pages"], records=records, excluded={})


def _validate(capture):
    """Parse every record before touching the database."""
    require(capture["status"] == "unreviewed", "Expected an unreviewed capture")
    checks = capture.get("checks")  # Written by a resumable capture.
    require(checks is None or checks["rechecked"] == checks["responses"], "Some saved pages were never checked again; capture again")
    batch = {}
    for item in capture["records"]:
        source, model, _, key, _ = TYPES[item["type"]]
        require(source == capture["source"], "Record type does not belong to this source")
        record = model.model_validate(item["fields"])
        require(getattr(record, key) == item["native_id"], "Record key mismatch")
        require(type(item["page"]) is int and 0 <= item["page"] < len(capture["pages"]), "Missing page")
        page = capture["pages"][item["page"]]
        when = datetime.fromisoformat(page["retrieved_at"])
        require(when.tzinfo is not None, "Retrieval time needs a zone")
        version = item.get("source_version")
        version = datetime.fromisoformat(version) if version else None
        require(version is None or version.tzinfo is not None, "Source version needs a zone")
        identity, digest = (item["type"], item["native_id"]), revision(record)
        if identity in batch:
            require(batch[identity]["revision"] == digest, "Conflicting revisions in one batch")
            continue
        batch[identity] = dict(type=item["type"], source=source, native_id=item["native_id"], line_sources=_line_sources(capture, item, record),
                               record=record, revision=digest, page=page, when=when, version=version)
    windows = [b for b in batch.values() if b["type"] == "award_window"]
    if windows:
        require(len(windows) == 1 and len(batch) == len(capture["records"]), "Expected one complete listing")
        _check_window(capture, windows[0], [b for b in batch.values() if b["type"] == "award_action"])
    return sorted(batch.values(), key=lambda b: TYPES[b["type"]][4])


# What may be withheld, and how the capture's scope must name it. A file cannot cast doubt on a record it never asked for.
ASKED = {"award_window": lambda s: [f"{s.get('recipient_uei')}:{s.get('start')}:{s.get('end')}"], "award_funding": lambda s: s.get("awards", ()),
         "recipient_profile": lambda s: s.get("recipients", ()), "recipient_family": lambda s: s.get("families", ()),
         "fund_code_listing": lambda s: s.get("fund_codes", ())}


def _withheld(capture, batch):
    """Records the source answered for without supporting them. Captures made before this was kept have none."""
    found = {}
    for item in capture.get("withheld") or ():
        kind, native, page = item["type"], item["native_id"], item["page"]
        require(kind in ASKED and TYPES[kind][0] == capture["source"] and native in ASKED[kind](capture["scope"]), "Withheld record was not asked for")
        require((kind, native) not in found and not any((b["type"], b["native_id"]) == (kind, native) for b in batch), "Record both withheld and given")
        require(type(page) is int and 0 <= page < len(capture["pages"]), "Missing page")
        when = datetime.fromisoformat(capture["pages"][page]["retrieved_at"])
        require(when.tzinfo is not None, "Retrieval time needs a zone")
        found[kind, native] = dict(type=kind, native_id=native, reason=item["reason"], page=capture["pages"][page], when=when)
    return list(found.values())


def _keep_withheld(conn, run, items):
    """Store the refused refresh beside the last valid record, which stays as it is."""
    for item in items:
        stored = conn.execute("SELECT 1 FROM provenance WHERE record_type=%s AND native_id=%s LIMIT 1", (item["type"], item["native_id"])).fetchone()
        again = conn.execute("SELECT 1 FROM withheld_refresh WHERE (record_type, native_id, reason, observed_at)=(%s,%s,%s,%s)",
                             (item["type"], item["native_id"], item["reason"], item["when"])).fetchone()
        # A recipient that may be a person leaves only a count, unless a record of it is already in use.
        if again or item["reason"] == "organization_status_unresolved" and not stored:
            continue
        page = item["page"]
        conn.execute("""INSERT INTO withheld_refresh(run_id, record_type, native_id, reason, page_id, observed_at) VALUES (%s,%s,%s,%s,%s,%s)""",
                     (run, item["type"], item["native_id"], item["reason"], _source_page(conn, run, page), item["when"]))


def _source_page(conn, run, page):
    request = page.get("request")
    return conn.execute("""INSERT INTO source_page(run_id, public_url, request, retrieved_at, payload_sha256) VALUES (%s,%s,%s,%s,%s) RETURNING id""",
                        (run, page["public_url"], None if request is None else Jsonb(request), page["retrieved_at"], page["payload_sha256"])).fetchone()["id"]


def _line_sources(capture, item, record):
    """The source pages behind each funding line, or None in a capture made before they were kept.

    Every line must equal the sum of its rows page by page, and no source row may serve twice."""
    if item.get("line_sources") is None:
        return None
    require(item["type"] == "award_funding" and len(item["line_sources"]) == len(record.lines), "Source pages do not match the lines")
    found, used = [], set()
    for line, parts in zip(record.lines, item["line_sources"]):
        parts = [LineSource.model_validate(p) for p in parts]
        require(len({p.page for p in parts}) == len(parts), "Repeated source page")
        require((sum(len(p.positions) for p in parts), sum(p.obligation for p in parts), sum(p.reductions for p in parts))
                == (line.source_rows, line.obligation, line.source_reductions), "Source pages do not add up to the line")
        for part in parts:
            require(part.page < len(capture["pages"]), "Missing page")
            page = capture["pages"][part.page]
            require(page["public_url"].endswith(FUNDING_PATH) and (page.get("request") or {}).get("award_id") == record.award_id,
                    "Source page belongs to another request")
            rows = {(part.page, n) for n in part.positions}
            require(not rows & used, "One source row used twice")
            used |= rows
        found.append([(p, capture["pages"][p.page]) for p in parts])
    return found


def _check_window(capture, item, actions):
    """An incomplete or misdated listing could wrongly retire previously accepted transactions."""
    w = item["record"]
    start, end, uei = w.start_date, w.end_date, w.recipient_uei
    require(spending.FIRST <= start <= end <= spending.LAST and (end - start).days < spending.MAX_DAYS,
            "Invalid listing dates")
    require(w.window_id == f"{uei}:{start}:{end}" and
            capture["scope"] == dict(recipient_uei=uei, start=str(start), end=str(end)), "Listing scope mismatch")
    request = item["page"].get("request") or {}
    filters = request.get("filters", {})
    require(item["page"] is capture["pages"][0] and request.get("page") == 1
            and filters == dict(recipient_search_text=[uei], award_type_codes=list("ABCD"),
                                time_period=[dict(start_date=str(start), end_date=str(end))]),
            "Missing first search page for listing")
    for action in actions:
        record = action["record"]
        require(record.recipient_uei == uei and start <= record.action_date <= end and action["when"] >= item["when"],
                "Action outside listing scope")
    require(sorted(t.transaction_id for t in w.transactions) == sorted(a["native_id"] for a in actions),
            "Listing transactions do not match actions")
    require(w.net_obligation == sum(a["record"].obligation for a in actions), "Listing total does not match actions")


def load(capture, dsn=None):
    """Load one capture and return run counts. Failures roll back and leave a failed run record."""
    digest = sha256(json.dumps(capture, sort_keys=True, default=str).encode()).hexdigest()
    with db.connect(dsn) as conn:
        run = conn.execute("INSERT INTO ingest_run(source, scope, capture_sha256) VALUES (%s, %s, %s) RETURNING id",
                           (capture["source"], Jsonb(capture["scope"]), digest)).fetchone()["id"]
    try:
        batch = _validate(capture)
        withheld = _withheld(capture, batch)
        with db.connect(dsn) as conn:
            # Loads of one source are serialized, so two runs cannot both see "no current revision".
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("fiscaliq.ingest." + capture["source"],))
            counts = dict(COUNTS)
            for item in batch:
                counts[_apply(conn, run, item)] += 1
            _keep_withheld(conn, run, withheld)
            conn.execute("""UPDATE ingest_run SET status='succeeded', finished_at=clock_timestamp(),
                inserted=%(inserted)s, revised=%(revised)s, unchanged=%(unchanged)s, stale=%(stale)s, conflict=%(conflict)s,
                excluded=%(excluded)s WHERE id=%(run)s""",
                         {**counts, "excluded": Jsonb(capture["excluded"]), "run": run})
    except BaseException as exc:
        with db.connect(dsn) as conn:
            conn.execute("UPDATE ingest_run SET status='failed', finished_at=clock_timestamp(), error=%s WHERE id=%s",
                         (type(exc).__name__, run))
        raise

    if counts["inserted"] or counts["revised"]:
        _refresh_statistics(dsn, batch)
    return dict(counts, run=run)


def _refresh_statistics(dsn, batch):
    """After a large load, stale row counts can make the reporting views many times slower until autovacuum catches up."""
    rows, tables = 0, {"provenance", "revision_event"}
    for item in batch:
        children = CHILDREN.get(item["type"], {})
        rows += 1 + sum(len(getattr(item["record"], field)) for field in children)
        tables |= {TYPES[item["type"]][2], *(child for child, _ in children.values())}
    if rows >= 200:
        with db.connect(dsn) as conn:
            conn.execute(sql.SQL("ANALYZE {}").format(sql.SQL(", ").join(map(sql.Identifier, sorted(tables)))))


def _apply(conn, run, item):
    kind, native = item["type"], item["native_id"]
    _, _, table, key, _ = TYPES[kind]
    current = conn.execute(sql.SQL("""SELECT p.id, p.projection, p.last_seen_at, p.source_version FROM {} t
        JOIN provenance p ON p.id = t.evidence WHERE t.{} = %s FOR UPDATE OF t""").format(
        sql.Identifier(table), sql.Identifier(key)), (native,)).fetchone()
    # A revision may return after being superseded, so its provenance row can already exist.
    row = conn.execute("""INSERT INTO provenance(source, record_type, native_id, revision, public_url,
          retrieved_at, last_seen_at, payload_sha256, run_id, projection, source_version, request)
        VALUES (%(source)s, %(type)s, %(native)s, %(revision)s, %(url)s, %(when)s, %(when)s, %(sha)s, %(run)s, %(projection)s,
          %(version)s, %(request)s)
        ON CONFLICT (source, record_type, native_id, revision)
        DO UPDATE SET last_seen_at = greatest(provenance.last_seen_at, excluded.last_seen_at),
          source_version = greatest(provenance.source_version, excluded.source_version)
        RETURNING id, (xmax = 0) AS created""", dict(source=item["source"], type=kind, native=native, revision=item["revision"],
                              url=item["page"]["public_url"], when=item["when"],
                              sha=item["page"]["payload_sha256"], run=run, version=item["version"],
                              request=Jsonb(item["page"]["request"]) if item["page"].get("request") else None,
                              projection=Jsonb(item["record"].model_dump(mode="json")))).fetchone()
    observed = row["id"]
    _write_sources(conn, run, observed, item["line_sources"])
    if current and current["id"] == observed:
        return "unchanged"
    field = SOURCE_ORDER.get(kind)
    ahead = getattr(item["record"], field) - current["projection"][field] if field and current else 0
    if ahead < 0 and not row["created"]:
        return "unchanged"  # Seen before, and still describes an earlier period.
    outcome, basis = ("inserted", "first") if current is None else _order(item, current, ahead)
    conn.execute("""INSERT INTO revision_event(run_id, previous, observed, outcome, basis, source_version, seen_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                 (run, current and current["id"], observed, outcome, basis, item["version"], item["when"]))
    if outcome in ("inserted", "revised"):
        _write(conn, kind, native, item["record"], observed)
    return outcome


def _write_sources(conn, run, evidence, lines):
    """Keep the pages first seen for this revision. Seeing the same content again adds nothing new, but it
    can supply pages for a revision captured before they were kept."""
    if not lines or conn.execute("SELECT 1 FROM funding_line_source WHERE evidence=%s LIMIT 1", (evidence,)).fetchone():
        return
    pages, parts = {}, []
    for number, line in enumerate(lines, 1):
        for part, page in line:
            if part.page not in pages:
                pages[part.page] = _source_page(conn, run, page)
            parts.append((evidence, number, pages[part.page], part.positions, part.obligation, part.reductions))
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO funding_line_source VALUES (%s,%s,%s,%s,%s,%s)", parts)


def _order(item, current, ahead):
    """Decide between two different contents for one record, and say what the decision rests on.

    The source's own version beats retrieval time. When neither can order the two, the result is a
    conflict: the accepted row stays, and reporting views hold it out until newer evidence arrives.
    """
    if ahead:
        return ("revised" if ahead > 0 else "stale"), "source_period"
    new, old, basis = item["version"], current["source_version"], "source_version"
    if old and not new:
        return "stale", basis  # Nothing shows that an unversioned copy is newer.
    if not old:
        new, old, basis = item["when"], current["last_seen_at"], "retrieval"
    return ("conflict" if new == old else "revised" if new > old else "stale"), basis


def _write(conn, kind, native, record, evidence):
    _, model, table, key, _ = TYPES[kind]
    children = CHILDREN.get(kind, {})
    values = {f: getattr(record, f) for f in model.model_fields if f not in children}
    name = values.pop("client_name", None)
    values["evidence"] = evidence
    columns = [sql.Identifier(c) for c in values]
    conn.execute(sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT ({}) DO UPDATE SET {}").format(
        sql.Identifier(table), sql.SQL(",").join(columns),
        sql.SQL(",").join(sql.Placeholder() * len(columns)), sql.Identifier(key),
        sql.SQL(",").join(sql.SQL("{0}=excluded.{0}").format(c) for c in columns)), list(values.values()))
    for field, (child, shape) in children.items():
        conn.execute(sql.SQL("DELETE FROM {} WHERE {}=%s").format(
            sql.Identifier(child), sql.Identifier(key)), (native,))
        entries = [{key: native, **shape(entry)} for entry in getattr(record, field)]
        if child == "award_funding_line":
            entries = [dict(row, line_no=n) for n, row in enumerate(entries, 1)]  # Ties the line to its source pages.
        if entries:
            with conn.cursor() as cur:
                cur.executemany(sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                    sql.Identifier(child), sql.SQL(",").join(map(sql.Identifier, entries[0])),
                    sql.SQL(",").join(sql.Placeholder() * len(entries[0]))), [list(row.values()) for row in entries])
    for scheme, identifier, name, lead in _entities(kind, native, values, name, record):
        # A source without a name never erases one, and a name seen in passing only fills a gap.
        conn.execute("""INSERT INTO source_entity(scheme, identifier, name, evidence) VALUES (%s,%s,%s,%s)
            ON CONFLICT (scheme, identifier) DO UPDATE SET name=excluded.name, evidence=excluded.evidence
            WHERE excluded.name IS NOT NULL AND source_entity.name IS DISTINCT FROM excluded.name
              AND (%s OR source_entity.name IS NULL)""", (scheme, identifier, name, evidence, lead))


def _entities(kind, native, values, name, record):
    """(scheme, identifier, name, whether this record decides the name) for each entity a record mentions."""
    if kind in ("award_action", "award_window"):
        return [("uei", values["recipient_uei"], None, True)]
    if kind == "lda_filing":
        return [("lda_client", values["client_id"], name, True)]
    if kind == "fec_committee":
        return [("fec_committee", native, values["name"], True)]
    if kind == "recipient_profile":
        return [("uei", native, record.name, True), *(("uei", p.parent_uei, None, False) for p in record.parents)]
    if kind == "recipient_family":
        return [("uei", record.searched_uei, None, True), *(("uei", m.member_uei, None, False) for m in record.members)]
    return []
