"""Operator commands. Run `python -m fiscaliq --help`."""
import argparse
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from . import appropriations, congress, db, entities, fec, ingest, laws, lda, recipients, reviewers, spending
from .journal import Paused, SourceChanged
from .transport import HttpTransport


LAW_DECISIONS = {"approve-law": "approved", "reject-law": "rejected", "withdraw-law": "withdrawn"}
# Captures that choose their own records when none are named, and what they then ask for.
RETRYABLE = {"capture-recipients": "recipient_profile", "capture-families": "recipient_family", "capture-funding": "award_funding"}
APPROPRIATION_DECISIONS = {"approve-appropriation": "approved", "reject-appropriation": "rejected", "withdraw-appropriation": "withdrawn"}


def _write(sample, directory, name):
    dest = Path(directory).resolve()
    if dest.is_relative_to(db.SQL.parent):
        raise SystemExit("Use a private directory outside the repository")
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = dest / f"{name}.staging.json"
    if path.exists():  # A repeat of the same request is a new observation, never a reason to lose it.
        path = dest / f"{name}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.staging.json"
    with open(path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as out:
        json.dump(sample, out, indent=2, default=str)
    print(f"{path}: {len(sample['records'])} unreviewed records, excluded {sample['excluded']}")
    for item in sample.get("withheld") or ():
        print(f"  withheld: {item['type']} {item['native_id']} ({item['reason']})")


def _resumable(args, name, run):
    """Go on with a large capture. The staging file appears only once the whole capture has passed its checks."""
    if args.budget < 1:
        raise SystemExit("Allow at least one request")
    path = Path(args.directory).resolve() / f"{name}.journal"
    if args.restart and path.exists():
        aside = path.with_name(f"{path.name}.set-aside-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
        path.rename(aside)
        print(f"Earlier pages kept in {aside}")
    capture = spending.journal(path, args.budget)
    opened = []

    def journal(*given):
        opened.append(capture(*given))
        return opened[0]
    try:
        sample = run(journal)
        _write(sample, args.directory, f"{name}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
        path.rename(path.with_name(path.name + ".finished"))
    except Paused as exc:
        print(f"Paused: {exc}. Run the same command again to go on. Nothing can be loaded yet.")
        return 3
    except SourceChanged as exc:
        raise SystemExit(f"{exc}. Use --restart; the saved pages are set aside, not deleted.")
    finally:
        for item in opened:
            item.close()
    return 0


def _left_out(conn, command):
    """Say what the default list leaves out, so that a refusal is neither repeated without end nor forgotten."""
    if left := entities.unsupported(conn, RETRYABLE[command]):
        print(f"Left out {len(left)} refused before: {', '.join(left[:5])}{' and others' if len(left) > 5 else ''}. Name them or use --retry-refused to ask again.")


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
    p = sub.add_parser("capture-related", help="bills Congress.gov relates to given bills, or to cited bills that did not become law")
    p.add_argument("directory"), p.add_argument("bills", nargs="*")
    p = sub.add_parser("capture-awards", help="every contract action for one approved UEI, at most 92 days at a time")
    p.add_argument("uei"), p.add_argument("start", type=date.fromisoformat), p.add_argument("end", type=date.fromisoformat), p.add_argument("directory")
    p = sub.add_parser("capture-recipients", help="names and stated parents of given UEIs, or of loaded recipients without any")
    p.add_argument("directory"), p.add_argument("ueis", nargs="*")
    p = sub.add_parser("capture-families", help="yearly contract totals of approved recipients and of the recipients under them")
    p.add_argument("directory"), p.add_argument("ueis", nargs="*", help="approved UEIs or their stated parents")
    p.add_argument("--year", type=int, action="append", choices=list(recipients.YEARS), help="repeat for several; all years by default")
    p = sub.add_parser("capture-funding", help="federal accounts behind given awards, or behind approved awards without any")
    p.add_argument("directory"), p.add_argument("awards", nargs="*")
    for name in RETRYABLE:
        sub.choices[name].add_argument("--retry-refused", action="store_true", help="also ask again for records the source could not support before")
    for name in ("capture-awards", "capture-funding"):
        p = sub.choices[name]
        p.add_argument("--resumable", action="store_true", help="save each page and go on in later runs, for awards beyond 1,000 rows")
        p.add_argument("--budget", type=int, default=200, help="new requests in this run (with --resumable)")
        p.add_argument("--restart", action="store_true", help="set the saved pages aside and begin again")
    p = sub.add_parser("capture-fund-codes", help="laws named by fund codes, and the accounts under given codes or those on approved awards")
    p.add_argument("directory"), p.add_argument("codes", nargs="*")
    p = sub.add_parser("capture-laws", help="enactment of public laws such as 117-58, or of those named on approved awards or by cited bills")
    p.add_argument("directory"), p.add_argument("laws", nargs="*")
    p = sub.add_parser("capture-law-text", help="appropriation paragraphs of public laws such as 118-42, from GovInfo")
    p.add_argument("directory"), p.add_argument("laws", nargs="+")
    p = sub.add_parser("capture-treasury-accounts", help="Treasury accounts under given federal accounts, or those behind approved awards")
    p.add_argument("directory"), p.add_argument("accounts", nargs="*")
    p = sub.add_parser("ingest", help="load a staging file")
    p.add_argument("file", type=Path)
    p = sub.add_parser("add-organization")
    p.add_argument("id"), p.add_argument("name"), p.add_argument("sector"), p.add_argument("--alias", action="append", default=[])
    sub.add_parser("propose", help="refresh name-based mapping proposals")
    sub.add_parser("queue", help="list entities awaiting a decision")
    sub.add_parser("refreshes", help="list records whose newest reading was refused, and the earlier reading still in use")
    sub.add_parser("quarantine", help="list earlier approvals that an authenticated reviewer must repeat")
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
    p = sub.add_parser("appropriation-queue", help="list appropriation paragraphs and Treasury accounts awaiting a decision")
    p.add_argument("--account", help="list every paragraph with the same period for this federal account, not only matching titles")
    for name in APPROPRIATION_DECISIONS:
        p = sub.add_parser(name)
        p.add_argument("law_id"), p.add_argument("provision_key"), p.add_argument("treasury_account")
        p.add_argument("--source-event", required=True, type=int, help="last column from appropriation-queue")
        p.add_argument("--reviewer", required=True), p.add_argument("--rationale", required=True)
        if name == "approve-appropriation":
            p.add_argument("--crosswalk-url", required=True, help="official budget or Treasury source that states the account")
            p.add_argument("--crosswalk-locator", required=True, help="page or table in that source")
    p = sub.add_parser("enroll-reviewer", help="tie a person to their own database login (run as the database owner)")
    p.add_argument("name"), p.add_argument("login")
    sub.add_parser("contested", help="show records whose source gave conflicting contents")
    p = sub.add_parser("resolve-contested", help="choose one content (run with the reviewer's own login)")
    p.add_argument("record_type"), p.add_argument("native_id")
    p.add_argument("--keep", required=True, help="revision to keep, from `contested`")
    p.add_argument("--seen", required=True, action="append", help="every full revision compared, including the one kept; repeat the option")
    sub.add_parser("apply-resolutions", help="load the contents reviewers chose (run as the operator)")
    for name in ("approve", "reject", "revoke", "resolve-contested", *LAW_DECISIONS):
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
    elif args.command == "capture-related":
        bills = args.bills
        if not bills:
            with db.connect(read_only=True) as conn:
                bills = [r["bill_id"] for r in conn.execute("""SELECT DISTINCT bill_id FROM organization_bill WHERE outcome <> 'enacted'
                    AND bill_id NOT IN (SELECT bill_id FROM bill_relation_list) ORDER BY 1 LIMIT 100""")]
        if not bills:
            raise SystemExit("No cited bills are waiting")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        _write(congress.capture_related(bills, HttpTransport()), args.directory, f"related-{stamp}-{len(bills)}")
    elif args.command == "capture-awards":
        with db.connect(read_only=True) as conn:
            approved = conn.execute("""SELECT 1 FROM approved_mapping WHERE scheme='uei' AND identifier=%s
                AND period @> daterange(%s, %s, '[]')""", (args.uei, args.start, args.end)).fetchone()
        if not approved:
            raise SystemExit("This UEI has no approved mapping for the whole window")
        name = f"awards-{args.uei}-{args.start}-{args.end}"
        if args.resumable:
            return _resumable(args, name, lambda capture: spending.capture_window(args.uei, args.start, args.end, HttpTransport(timeout=90), capture))
        _write(spending.capture_window(args.uei, args.start, args.end, HttpTransport()), args.directory, name)
    elif args.command in ("capture-recipients", "capture-families"):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        with db.connect(read_only=True) as conn:
            if not args.ueis and not args.retry_refused:
                _left_out(conn, args.command)
            if args.command == "capture-recipients":
                wanted = args.ueis or recipients.unnamed(conn, retry=args.retry_refused)
            else:
                wanted, refused = recipients.searchable(conn, args.ueis, args.year or recipients.YEARS, args.retry_refused)
                if refused:
                    raise SystemExit(f"Neither approved nor a stated parent of an approved recipient: {', '.join(refused)}")
        if not wanted:
            raise SystemExit("No recipients are waiting")
        run = recipients.capture_profiles if args.command == "capture-recipients" else recipients.capture_families
        _write(run(wanted, HttpTransport(timeout=90)), args.directory, f"{args.command[8:]}-{stamp}-{len(wanted)}")
    elif args.command == "capture-funding":
        awards = args.awards
        if args.resumable:
            if not awards:
                raise SystemExit("Name the awards, so that every run means the same capture")
            name = "funding-" + sha256("\n".join(sorted(set(awards))).encode()).hexdigest()[:12]
            return _resumable(args, name, lambda capture: spending.capture_funding(awards, HttpTransport(timeout=90), capture))
        if not awards:
            with db.connect(read_only=True) as conn:
                if not args.retry_refused:
                    _left_out(conn, args.command)
                awards = [r["award_id"] for r in conn.execute("""SELECT DISTINCT award_id FROM contract_action c WHERE NOT EXISTS (
                    SELECT 1 FROM award_funding f WHERE f.award_id=c.award_id) AND (%s OR NOT EXISTS (SELECT 1 FROM refresh_standing r
                      WHERE r.record_type='award_funding' AND r.native_id=c.award_id AND r.standing='never_loaded')) ORDER BY 1 LIMIT 50""", (args.retry_refused,))]
        if not awards:
            raise SystemExit("No approved awards are waiting")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        _write(spending.capture_funding(awards, HttpTransport()), args.directory, f"funding-{stamp}-{len(awards)}")
    elif args.command in ("capture-fund-codes", "capture-laws"):
        wanted = args.codes if args.command == "capture-fund-codes" else args.laws
        if not wanted:
            with db.connect(read_only=True) as conn:
                wanted = [r["id"] for r in conn.execute(
                    "SELECT fund_code AS id FROM funding_line WHERE fund_code IS NOT NULL GROUP BY 1 ORDER BY fund_code IN (SELECT fund_code FROM fund_code_law), 1 LIMIT 20"
                    if args.command == "capture-fund-codes" else
                    """SELECT DISTINCT law_id AS id FROM (SELECT law_id FROM fund_code_law JOIN funding_line USING (fund_code)
                         UNION SELECT substring(law_number FROM '^Public Law ([0-9]+-[0-9]+)$') FROM legislation
                           JOIN organization_bill USING (bill_id)
                         UNION SELECT listed_law_id FROM bill_relation JOIN organization_bill USING (bill_id)
                           WHERE outcome <> 'enacted' AND listed_law_id IS NOT NULL) l
                       WHERE law_id IS NOT NULL AND law_id NOT IN (SELECT law_id FROM enacted_law) ORDER BY 1 LIMIT 50""")]
        if not wanted:
            raise SystemExit("Nothing on approved awards or cited bills is waiting")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        run = laws.capture_codes if args.command == "capture-fund-codes" else laws.capture_laws
        # The source computes an account listing on first request, which can take over a minute.
        _write(run(wanted, HttpTransport(timeout=120)), args.directory, f"{args.command[8:]}-{stamp}")
    elif args.command == "capture-law-text":
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        _write(appropriations.capture_text(args.laws, HttpTransport(timeout=120)), args.directory, f"law-text-{stamp}")
    elif args.command == "capture-treasury-accounts":
        wanted = args.accounts
        if not wanted:
            with db.connect(read_only=True) as conn:
                wanted = [r["federal_account"] for r in conn.execute("""SELECT DISTINCT federal_account FROM funding_line f
                    WHERE NOT EXISTS (SELECT 1 FROM treasury_account a WHERE a.federal_account=f.federal_account) ORDER BY 1 LIMIT 40""")]
        if not wanted:
            raise SystemExit("No account behind an approved award is waiting")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        _write(appropriations.capture_accounts(wanted, HttpTransport()), args.directory, f"treasury-accounts-{stamp}")
    elif args.command == "ingest":
        text = args.file.read_text(encoding="utf-8")
        if '"kind":"fiscaliq-journal"' in text[:4000]:
            raise SystemExit("This is an unfinished capture. Finish it first; the finished run writes a .staging.json file")
        sample = json.loads(text)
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
                accounts = reconcile.funding_differences(conn) + reconcile.law_differences(conn) + reconcile.appropriation_differences(conn)
                accounts += reconcile.approval_differences(conn) + reconcile.citation_differences(conn)
                accounts += reconcile.quarter_differences(conn) + reconcile.related_differences(conn)
                accounts += reconcile.standing_differences(conn) + reconcile.source_page_differences(conn)
                accounts += reconcile.control_differences(conn) + reconcile.refresh_differences(conn) + reconcile.support_differences(conn)
                accounts += reconcile.family_differences(conn) + reconcile.recipient_year_differences(conn)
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
                    print(r["scheme"], r["identifier"], r["name"] or "(no name)", "->", r["org_id"] or "no proposal", "" if r["score"] is None else r["score"],
                          r["method"] or "", *(f"{k['uei']} in {', '.join(map(str, k['years'])) or 'no stated year'}" for k in (r["features"] or {}).get("links", ())),
                          *(f"also linked to {o}" for o in (r["features"] or {}).get("also", ())),
                          *([f"newest reading refused for {r['refreshes_withheld']} records; see refreshes"] if r["refreshes_withheld"] else []), sep="\t")
            elif args.command == "refreshes":
                for r in entities.refreshes(conn):
                    print(r["record_type"], r["native_id"], r["reason"], r["standing"], f"refused {r['withheld_at']:%Y-%m-%d}",
                          f"last valid reading {r['last_valid_at']:%Y-%m-%d}" if r["last_valid_at"] else "nothing in use", f"{r['attempts']} attempts", r["public_url"], sep="\t")
            elif args.command == "quarantine":
                for r in entities.quarantine(conn):
                    print(r["review_id"], r["scheme"], r["identifier"], r["observed_name"] or "(no name)", r["org_id"], r["relation"],
                          r["valid_from"], r["valid_to"] or "open", sep="\t")
                for r in laws.quarantine(conn):
                    print(r["review_id"], "fund_code", r["fund_code"], r["law_id"], r["federal_account"], r["account_title"], r["source_event"], sep="\t")
            elif args.command == "law-queue":
                for r in laws.queue(conn):
                    print(r["fund_code"], r["law_id"], r["federal_account"], r["account_title"], r["status"], r["awards"], r["obligation"], r["text_url"],
                          f"{r['awards_not_refreshed']} awards and {'the' if r['listing_not_refreshed'] else 'no'} account listing shown from an earlier reading", r["source_event"], sep="\t")
            elif args.command in LAW_DECISIONS:
                _confirm(args.federal_account)
                print("Review", laws.decide(conn, fund_code=args.fund_code, law_id=args.law_id, federal_account=args.federal_account,
                                            decision=LAW_DECISIONS[args.command], expected_event=getattr(args, "source_event", None),
                                            locator=getattr(args, "locator", None), reviewer=args.reviewer,
                                            evidence_url=args.evidence_url, rationale=args.rationale))
            elif args.command == "appropriation-queue":
                for r in appropriations.queue(conn, args.account):
                    print(r["law_id"], r["provision_key"], r["treasury_account"], r["heading"], r["account_title"], r["amount"], r["first_year"],
                          r["last_year"] or "no year", r["statute_page"], "same title" if r["same_title"] else "", r["status"], r["source_event"], sep="\t")
            elif args.command in APPROPRIATION_DECISIONS:
                _confirm(args.treasury_account)
                print("Review", appropriations.decide(
                    conn, law_id=args.law_id, provision_key=args.provision_key, treasury_account=args.treasury_account,
                    decision=APPROPRIATION_DECISIONS[args.command], expected_event=args.source_event, reviewer=args.reviewer, rationale=args.rationale,
                    crosswalk_url=getattr(args, "crosswalk_url", None), crosswalk_locator=getattr(args, "crosswalk_locator", None)))
            elif args.command == "enroll-reviewer":
                reviewers.enroll(conn, args.name, args.login)
                print("Enrolled")
            elif args.command == "contested":
                for item in reviewers.contested(conn):
                    print(item["record_type"], item["native_id"], f"cannot be ordered by {item['basis']} at {item['order_at']}")
                    for c in item["contents"]:
                        print(" ", c["revision"], "in use" if c["accepted"] else "other", json.dumps(c["differs"]), c["public_url"], sep="\t")
            elif args.command == "resolve-contested":
                _confirm(args.native_id)
                print("Resolution", reviewers.resolve(conn, record_type=args.record_type, native_id=args.native_id, keep=args.keep, seen=args.seen,
                                                      reviewer=args.reviewer, evidence_url=args.evidence_url, rationale=args.rationale))
            elif args.command == "apply-resolutions":
                print(reviewers.apply(conn), "applied")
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
