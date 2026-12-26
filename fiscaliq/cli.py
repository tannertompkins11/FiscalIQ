"""Operator commands. Run `python -m fiscaliq --help`."""
import argparse
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys

from . import congress, db, entities, fec, ingest, laws, lda, spending
from .transport import HttpTransport


LAW_DECISIONS = {"approve-law": "approved", "reject-law": "rejected", "withdraw-law": "withdrawn"}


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
    p = sub.add_parser("capture-awards", help="every contract action for one approved UEI, at most 92 days at a time")
    p.add_argument("uei"), p.add_argument("start", type=date.fromisoformat), p.add_argument("end", type=date.fromisoformat), p.add_argument("directory")
    p = sub.add_parser("capture-funding", help="federal accounts behind given awards, or behind approved awards without any")
    p.add_argument("directory"), p.add_argument("awards", nargs="*")
    p = sub.add_parser("capture-fund-codes", help="laws named by fund codes, and the accounts under given codes or those on approved awards")
    p.add_argument("directory"), p.add_argument("codes", nargs="*")
    p = sub.add_parser("capture-laws", help="enactment of public laws such as 117-58, or of those named on approved awards")
    p.add_argument("directory"), p.add_argument("laws", nargs="*")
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
    sub.add_parser("law-queue", help="list law-to-account links awaiting a decision")
    for name in LAW_DECISIONS:
        p = sub.add_parser(name)
        p.add_argument("fund_code"), p.add_argument("law_id"), p.add_argument("federal_account")
        if name == "approve-law":
            p.add_argument("--source-event", required=True, type=int, help="last column from law-queue")
            p.add_argument("--locator", required=True, help="section and page of the enacted text, e.g. 'Div. J, title III, 135 Stat. 1370'")
    for name in ("approve", "reject", "revoke", *LAW_DECISIONS):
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
    elif args.command == "capture-awards":
        with db.connect(read_only=True) as conn:
            approved = conn.execute("""SELECT 1 FROM approved_mapping WHERE scheme='uei' AND identifier=%s
                AND period @> daterange(%s, %s, '[]')""", (args.uei, args.start, args.end)).fetchone()
        if not approved:
            raise SystemExit("This UEI has no approved mapping for the whole window")
        _write(spending.capture_window(args.uei, args.start, args.end, HttpTransport()), args.directory,
               f"awards-{args.uei}-{args.start}-{args.end}")
    elif args.command == "capture-funding":
        awards = args.awards
        if not awards:
            with db.connect(read_only=True) as conn:
                awards = [r["award_id"] for r in conn.execute("""SELECT DISTINCT award_id FROM contract_action c WHERE NOT EXISTS (
                    SELECT 1 FROM award_funding f WHERE f.award_id=c.award_id) ORDER BY 1 LIMIT 50""")]
        if not awards:
            raise SystemExit("No approved awards are waiting")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        _write(spending.capture_funding(awards, HttpTransport()), args.directory, f"funding-{stamp}-{len(awards)}")
    elif args.command in ("capture-fund-codes", "capture-laws"):
        wanted = args.codes if args.command == "capture-fund-codes" else args.laws
        if not wanted:
            with db.connect(read_only=True) as conn:
                wanted = [r["id"] for r in conn.execute(
                    "SELECT DISTINCT fund_code AS id FROM funding_line WHERE fund_code IS NOT NULL ORDER BY 1 LIMIT 20"
                    if args.command == "capture-fund-codes" else
                    """SELECT DISTINCT law_id AS id FROM fund_code_law JOIN funding_line USING (fund_code)
                       WHERE law_id NOT IN (SELECT law_id FROM enacted_law) ORDER BY 1 LIMIT 50""")]
        if not wanted:
            raise SystemExit("Nothing on approved awards is waiting")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        run = laws.capture_codes if args.command == "capture-fund-codes" else laws.capture_laws
        # The source computes an account listing on first request, which can take over a minute.
        _write(run(wanted, HttpTransport(timeout=120)), args.directory, f"{args.command[8:]}-{stamp}")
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
                accounts = reconcile.funding_differences(conn) + reconcile.law_differences(conn)
                if diff.empty and not accounts:
                    print("Reconciled")
                    return 0
                print(diff.to_string(index=False) if len(diff) else "", *accounts, sep="\n")
                return 1
    else:
        with db.connect() as conn:
            if args.command == "add-organization":
                entities.add_organization(conn, args.id, args.name, args.sector, args.alias)
            elif args.command == "propose":
                print(entities.propose(conn), "proposals")
            elif args.command == "queue":
                for r in entities.queue(conn):
                    print(r["scheme"], r["identifier"], r["name"] or "(no name)", "->", r["org_id"] or "no proposal", r["score"] or "", sep="\t")
            elif args.command == "law-queue":
                for r in laws.queue(conn):
                    print(r["fund_code"], r["law_id"], r["federal_account"], r["account_title"], r["status"], r["awards"], r["obligation"], r["text_url"], r["source_event"], sep="\t")
            elif args.command in LAW_DECISIONS:
                _confirm(args.federal_account)
                print("Review", laws.decide(conn, fund_code=args.fund_code, law_id=args.law_id, federal_account=args.federal_account,
                                            decision=LAW_DECISIONS[args.command], expected_event=getattr(args, "source_event", None),
                                            locator=getattr(args, "locator", None), reviewer=args.reviewer,
                                            evidence_url=args.evidence_url, rationale=args.rationale))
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
