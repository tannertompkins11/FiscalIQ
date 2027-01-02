"""Entity resolution: explainable name proposals and append-only decisions by named people."""
from datetime import date
from difflib import SequenceMatcher
import re
import unicodedata

from psycopg.types.json import Jsonb

from .transport import require

LEGAL = {"inc", "incorporated", "corp", "corporation", "co", "company", "llc", "llp", "lp", "ltd", "limited",
         "plc", "holdings", "holding", "group", "the", "and", "of", "na", "usa", "us"}
PAC = {"pac", "political", "action", "committee", "federal", "employees", "employee", "good", "government",
       "fund", "for", "better"}
THRESHOLD = 0.6
# A guard against accidents, not authentication: it cannot prove who typed a name.
AUTOMATED = re.compile(r"\bAI\b|(?i:\b(gpt|chatgpt|gemini|copilot|bot|assistant|automated|claude (code|opus|sonnet|haiku))\b)")


def tokens(name, scheme=None):
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    words = re.findall(r"[a-z0-9]+", plain.replace("&", " and ").replace("'", "").replace(".", ""))
    drop = LEGAL | PAC if scheme == "fec_committee" else LEGAL
    return [w for w in words if w not in drop] or words


def score(observed, reference, scheme=None):
    """An explainable similarity aid. It is not a probability and never approves anything."""
    a, b = tokens(observed, scheme), tokens(reference)
    shared = set(a) & set(b)
    jaccard = len(shared) / len(set(a) | set(b))
    containment = len(shared) / min(len(set(a)), len(set(b)))
    sequence = SequenceMatcher(None, " ".join(a), " ".join(b)).ratio()
    value = 1.0 if a == b else min(0.95, 0.5 * jaccard + 0.2 * containment + 0.3 * sequence)
    return round(value, 3), dict(shared=sorted(shared), only_observed=sorted(set(a) - set(b)),
                                 only_reference=sorted(set(b) - set(a)), jaccard=round(jaccard, 3),
                                 sequence=round(sequence, 3))


def _stated_parents(conn):
    """{child: {parent: [years]}} as the source states it. A profile gives no year, so its parents add none."""
    found = {}
    for r in conn.execute("SELECT uei AS child, parent_uei AS parent FROM recipient_parent"):
        found.setdefault(r["child"], {}).setdefault(r["parent"], [])
    for r in conn.execute("""SELECT m.member_uei AS child, f.searched_uei AS parent, f.year FROM recipient_family_member m
            JOIN recipient_family f USING (family_id) WHERE m.member_uei <> f.searched_uei ORDER BY f.year"""):
        found.setdefault(r["child"], {}).setdefault(r["parent"], []).append(r["year"])
    return found


def _families(conn):
    """{(recipient, organization): (method, links)} for recipients whose stated parent or child is approved."""
    approved = {}
    for r in conn.execute("SELECT DISTINCT identifier, org_id FROM approved_mapping WHERE scheme='uei'"):
        approved.setdefault(r["identifier"], set()).add(r["org_id"])
    found = {}
    for child, parents in _stated_parents(conn).items():
        for parent, years in parents.items():
            for uei, relative, method in ((child, parent, "stated_parent"), (parent, child, "stated_child")):
                for org in approved.get(relative, ()):
                    known = found.setdefault((uei, org), (method, []))
                    if known[0] != method and method == "stated_parent":
                        known = found[uei, org] = (method, [])  # A stated parent says more than a stated child.
                    if known[0] == method:
                        known[1].append(dict(uei=relative, years=years))
    return found


def propose(conn):
    """Refresh proposals from names and from the parents the source states. Neither approves anything.

    A family link is proposed even when the names share nothing, because subsidiaries often keep their own.
    `also` lists other organizations with a link to the same recipient: units are sold, and parents change."""
    orgs = {}
    for row in conn.execute("""SELECT id, name AS label FROM organization
            UNION ALL SELECT org_id, alias FROM organization_alias"""):
        orgs.setdefault(row["id"], []).append(row["label"])
    alternates = {}
    for row in conn.execute("SELECT uei, name FROM recipient_alternate_name ORDER BY uei, name"):
        alternates.setdefault(row["uei"], []).append(row["name"])
    families = _families(conn)
    linked = {}
    for uei, org in families:
        linked.setdefault(uei, set()).add(org)
    rows = []
    entities = conn.execute("""SELECT e.scheme, e.identifier, e.name, c.connected_organization
        FROM source_entity e LEFT JOIN fec_committee c ON e.scheme='fec_committee' AND c.committee_id=e.identifier
        WHERE e.name IS NOT NULL""").fetchall()
    conn.execute("DELETE FROM mapping_proposal")
    for e in entities:
        recipient = e["scheme"] == "uei"
        names = [("reported_name", e["name"])]
        if (e["connected_organization"] or "").strip(" .").upper() not in ("", "NONE", "N/A"):
            names.append(("connected_organization", e["connected_organization"]))
        if recipient:
            names += [("alternate_name", n) for n in alternates.get(e["identifier"], ())]
        for org, labels in orgs.items():
            (value, features), method = max((( score(n, label, e["scheme"]), m) for m, n in names for label in labels),
                                            key=lambda x: x[0][0])
            family = families.get((e["identifier"], org)) if recipient else None
            if family:
                method, features = family[0], dict(features, links=sorted(family[1], key=lambda k: k["uei"]),
                                                   also=sorted(linked[e["identifier"]] - {org}))
            if family or value >= THRESHOLD:
                rows.append((e["scheme"], e["identifier"], org, value, method, Jsonb(features), e["name"]))
    with conn.cursor() as cur:
        cur.executemany("""INSERT INTO mapping_proposal(scheme, identifier, org_id, score, method, features, observed_name)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""", rows)
    return len(rows)


def queue(conn):
    """Everything still needing a decision, including entities with no proposal."""
    return conn.execute("""WITH stale AS MATERIALIZED (SELECT split_part(native_id, ':', 1) AS uei, count(*) AS n FROM refresh_standing
          WHERE record_type IN ('recipient_profile', 'recipient_family', 'award_window') GROUP BY 1)
        SELECT e.scheme, e.identifier, e.name, p.org_id, p.score, p.method, p.features,
          CASE WHEN e.scheme='uei' THEN coalesce((SELECT n FROM stale WHERE uei=e.identifier), 0) ELSE 0 END AS refreshes_withheld
        FROM source_entity e LEFT JOIN mapping_proposal p USING (scheme, identifier)
        WHERE NOT EXISTS (SELECT 1 FROM approved_mapping a WHERE a.scheme=e.scheme AND a.identifier=e.identifier)
          AND NOT EXISTS (SELECT 1 FROM mapping_review r WHERE r.scheme=e.scheme AND r.identifier=e.identifier
                AND r.decision='rejected' AND r.org_id=p.org_id)
          AND (p.org_id IS NOT NULL OR e.scheme='uei')
        ORDER BY coalesce(p.method='stated_parent', false) DESC, p.score DESC NULLS LAST, e.scheme, e.identifier""").fetchall()


def refreshes(conn):
    """Records whose newest reading was refused. Those still shown from an earlier reading come first."""
    return conn.execute("""SELECT r.*, p.public_url, p.request, p.payload_sha256 FROM refresh_standing r JOIN source_page p ON p.id=r.page_id
        ORDER BY r.standing, r.withheld_at, r.record_type, r.native_id""").fetchall()


def unsupported(conn, kind):
    """Records asked for and refused, with no earlier version in use. Asking again is a person's choice, not a default."""
    return [r["native_id"] for r in conn.execute("SELECT native_id FROM refresh_standing WHERE record_type=%s AND standing='never_loaded' ORDER BY 1", (kind,))]


def quarantine(conn):
    """Approvals made before logins were required. Each needs a new decision by an enrolled reviewer."""
    return conn.execute("SELECT * FROM open_quarantine ORDER BY org_id, scheme, identifier, valid_from").fetchall()


def add_organization(conn, org_id, name, sector, aliases=()):
    conn.execute("""INSERT INTO organization(id, name, sector) VALUES (%s,%s,%s)""", (org_id, name, sector))
    for alias in aliases:
        conn.execute("INSERT INTO organization_alias VALUES (%s,%s) ON CONFLICT DO NOTHING", (org_id, alias))


def _reviewer(conn, name, role):
    name = " ".join(name.split())
    require(" " in name and not AUTOMATED.search(name), "Reviews need the full name of a person")
    # An enrolled reviewer's own login cannot add names, so look first.
    if row := conn.execute("SELECT id FROM reviewer WHERE name=%s", (name,)).fetchone():
        return row["id"]
    conn.execute("INSERT INTO reviewer(name, role) VALUES (%s,%s) ON CONFLICT (name) DO NOTHING", (name, role))
    return conn.execute("SELECT id FROM reviewer WHERE name=%s", (name,)).fetchone()["id"]


def decide(conn, *, scheme, identifier, org_id, decision, reviewer, evidence_url, rationale,
           relation=None, valid_from: date | None = None, valid_to: date | None = None, role="reviewer"):
    """Record an approval or rejection. The database blocks overlapping approvals."""
    require(decision in ("approved", "rejected"), "Use revoke() to withdraw an approval")
    entity = conn.execute("SELECT name FROM source_entity WHERE scheme=%s AND identifier=%s",
                          (scheme, identifier)).fetchone()
    require(entity, "Unknown source entity")
    return conn.execute("""INSERT INTO mapping_review(scheme, identifier, org_id, decision, relation, valid_from,
          valid_to, reviewer_id, evidence_url, rationale, observed_name)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                        (scheme, identifier, org_id, decision, relation, valid_from, valid_to,
                         _reviewer(conn, reviewer, role), evidence_url, rationale,
                         entity["name"] or "")).fetchone()["id"]


def revoke(conn, review_id, *, reviewer, evidence_url, rationale, role="reviewer"):
    """Withdraw an approval. Its records leave every total in the same transaction."""
    row = conn.execute("SELECT * FROM mapping_review WHERE id=%s AND decision='approved'", (review_id,)).fetchone()
    require(row, "Unknown approval")
    return conn.execute("""INSERT INTO mapping_review(scheme, identifier, org_id, decision, reviewer_id,
          evidence_url, rationale, observed_name, revokes)
        VALUES (%s,%s,%s,'revoked',%s,%s,%s,%s,%s) RETURNING id""",
                        (row["scheme"], row["identifier"], row["org_id"], _reviewer(conn, reviewer, role),
                         evidence_url, rationale, row["observed_name"], review_id)).fetchone()["id"]
