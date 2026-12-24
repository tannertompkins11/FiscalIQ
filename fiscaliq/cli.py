"""Operator commands. Run `python -m fiscaliq --help`."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

from . import congress, db, entities, fec, ingest, lda
from .transport import HttpTransport


def _write(sample, directory, name):
    dest = Path(directory).resolve()
    if dest.is_relative_to(db.SQL.parent):
        raise SystemExit("Use a private directory outside the repository")
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = dest / f"{name}.staging.json"
    with path.open("x", encoding="utf-8") as out:
        json.dump(sample, out, indent=2, default=str)
    print(f"{path}: {len(sample['records'])} unreviewed records, excluded {sample['excluded']}")


def _confirm(identifier):
    """An approval is a person's decision, so it needs a person at a terminal."""
    if not sys.stdin.isatty():
        raise SystemExit("Mapping decisions must be made by a person in an interactive terminal")
    if input(f"Type {identifier} to record this decision: ").strip() != identifier:
        raise SystemExit("Not recorded")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fiscaliq", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("migrate", help="create or upgrade the schema")
    p.add_argument("--kind", choices=["synthetic", "production"])
    sub.add_parser("seed-synthetic", help="load the fictional demo dataset")
    p = sub.add_parser("capture-lda", help="lobbying reports for one client name and year")
    p.add_argument("client_name"), p.add_argument("year", type=int), p.add_argument("directory")
    p = sub.add_parser("capture-fec", help="one PAC and two-year period")
    p.add_argument("committee_id"), p.add_argument("cycle", type=int), p.add_argument("directory")
    p = sub.add_parser("capture-congress", help="bills such as 118-hr-1, or those cited by approved clients")
    p.add_argument("directory"), p.add_argument("bills", nargs="*")
    p = sub.add_parser("ingest", help="load a staging file")
    p.add_argument("file", type=Path)
    p = sub.add_parser("add-organization")
    p.add_argument("id"), p.add_argument("name"), p.add_argument("sector"), p.add_argument("--alias", action="append", default=[])
    sub.add_parser("propose", help="refresh name-based mapping proposals")
    sub.add_parser("queue", help="list entities awaiting a decision")
    for decision in ("approve", "reject"):
        p = sub.add_parser(decision)
        p.add_argument("scheme", choices=["uei", "lda_client", "fec_committee"]), p.add_argument("identifier"), p.add_argument("org_id")
        if decision == "approve":
            p.add_argument("--relation", required=True, choices=["same_entity", "subsidiary", "connected_pac"])
            p.add_argument("--from", dest="valid_from", required=True, type=date.fromisoformat)
            p.add_argument("--to", dest="valid_to", type=date.fromisoformat)
    p = sub.add_parser("revoke")
    p.add_argument("review_id", type=int)
    for name in ("approve", "reject", "revoke"):
        p = sub.choices[name]
        p.add_argument("--reviewer", required=True), p.add_argument("--evidence-url", required=True), p.add_argument("--rationale", required=True)
    sub.add_parser("reconcile", help="compare SQL totals with an independent pandas calculation")
    p = sub.add_parser("export", help="write the organization-year panel and its manifest")
    p.add_argument("directory")
    p = sub.add_parser("serve", help="run the API and dashboard on this machine")
    p.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    if args.command == "migrate":
        print("Applied:", ", ".join(db.migrate(kind=args.kind)) or "nothing pending")
    elif args.command == "seed-synthetic":
        from . import synthetic
        print(synthetic.seed())
    elif args.command == "capture-lda":
        slug = "-".join(entities.tokens(args.client_name))
        _write(lda.capture(args.client_name, args.year, HttpTransport()), args.directory, f"lda-{slug}-{args.year}")
    elif args.command == "capture-fec":
        _write(fec.capture(args.committee_id, args.cycle, HttpTransport()), args.directory, f"fec-{args.committee_id}-{args.cycle}")
    elif args.command == "capture-congress":
        bills = args.bills
        if not bills:
            with db.connect(read_only=True) as conn:
                bills = [r["bill_id"] for r in conn.execute("""SELECT DISTINCT bill_id FROM lda_bill_citation c
                    JOIN lobbying l ON l.filing_id=c.filing_uuid WHERE NOT EXISTS (SELECT 1 FROM legislation g
                    WHERE g.bill_id=c.bill_id) ORDER BY 1 LIMIT 100""")]
        if not bills:
            raise SystemExit("No cited bills are waiting")
        _write(congress.capture(bills, HttpTransport()), args.directory, f"congress-{date.today()}-{len(bills)}")
    elif args.command == "ingest":
        sample = json.loads(args.file.read_text(encoding="utf-8"))
        print(ingest.load(ingest.from_usaspending(sample) if "candidates" in sample else sample))
    elif args.command == "serve":
        import uvicorn
        uvicorn.run("fiscaliq.api:app", host="127.0.0.1", port=args.port)
    elif args.command in ("reconcile", "export"):
        from . import reconcile
        with db.connect(read_only=True) as conn:
            if args.command == "export":
                print(reconcile.export(conn, args.directory))
            else:
                diff = reconcile.differences(conn)
                print("Reconciled" if diff.empty else diff.to_string(index=False))
                return int(not diff.empty)
    else:
        with db.connect() as conn:
            if args.command == "add-organization":
                entities.add_organization(conn, args.id, args.name, args.sector, args.alias)
            elif args.command == "propose":
                print(entities.propose(conn), "proposals")
            elif args.command == "queue":
                for r in entities.queue(conn):
                    print(r["scheme"], r["identifier"], r["name"] or "(no name)", "->", r["org_id"] or "no proposal", r["score"] or "", sep="\t")
            elif args.command == "revoke":
                _confirm(str(args.review_id))
                print("Review", entities.revoke(conn, args.review_id, reviewer=args.reviewer, evidence_url=args.evidence_url, rationale=args.rationale))
            else:
                _confirm(args.identifier)
                extra = dict(relation=args.relation, valid_from=args.valid_from, valid_to=args.valid_to) if args.command == "approve" else {}
                print("Review", entities.decide(conn, scheme=args.scheme, identifier=args.identifier, org_id=args.org_id,
                                                decision={"approve": "approved", "reject": "rejected"}[args.command],
                                                reviewer=args.reviewer, evidence_url=args.evidence_url, rationale=args.rationale, **extra))
    return 0
