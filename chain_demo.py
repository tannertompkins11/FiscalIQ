"""Rebuild chain-demo.json, the offline example, from a freshly seeded fictional database.

Set FISCALIQ_DATABASE_URL to it, run this, then `npm run build`. tests/test_chains.py checks the result.
"""
import json
from pathlib import Path

from fastapi.testclient import TestClient

from fiscaliq.api import app

CHAIN = "/api/organizations/meridian-vale/chains/118-9901"


def stable(value):
    """Drop what changes with every load."""
    if isinstance(value, dict):
        return {k: stable(v) for k, v in value.items() if k not in ("retrieved_at", "payload_sha256")}
    return [stable(v) for v in value] if isinstance(value, list) else value


def main():
    with TestClient(app) as client:
        if client.get("/api/meta").json()["dataset"] != "synthetic":
            raise SystemExit("The offline example may only come from fictional data")
        detail = client.get(CHAIN).json()
        result = {k: detail[k] for k in ("law", "timeline", "citations", "funding", "appropriations")}
        result["lines"] = {}
        for quarter in detail["timeline"]:
            for show, present in (("counted", quarter["obligation"] is not None), ("held", quarter["held_lines"])):
                if present:
                    page = client.get(CHAIN + "/lines", params=dict(quarter=quarter["quarter_start"], show=show, limit=25)).json()
                    result["lines"].setdefault(quarter["quarter_start"], {})[show] = page
    Path(__file__).with_name("chain-demo.json").write_text(json.dumps(stable(result), indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
