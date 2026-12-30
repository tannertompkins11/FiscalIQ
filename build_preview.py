"""Bundle the built fictional explorer as a single file, without probing a hosted API."""
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent


def bundle():
    html, css, js = [(ROOT / name).read_text(encoding="utf-8") for name in ("index.html", "style.css", "app.js")]
    # A preview served by an HTTP viewer must stay offline even on a host with a FiscalIQ API.
    slots = {'<link rel="stylesheet" href="style.css">': f"<style>{css}</style>",
             '<script src="app.js"></script>': f"<script>{js}</script>"}
    if re.search(r"</style", css, re.I) or re.search(r"</script", js, re.I):
        raise ValueError("Unsafe inline closing tag")
    for tag, replacement in slots.items():
        if html.count(tag) != 1:
            raise ValueError(f"Expected a single {tag} in index.html")
        html = html.replace(tag, replacement)
    return html.replace("<head>", '<head><meta name="fiscaliq-offline" content="synthetic"><meta http-equiv="Content-Security-Policy" '
                        'content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; font-src data:; img-src data:; connect-src \'none\'">')


if __name__ == "__main__":
    destination = Path(sys.argv[1]) if len(sys.argv) == 2 else Path("FiscalIQ_Demo.html")
    if destination.name != "FiscalIQ_Demo.html":
        raise SystemExit("Choose a destination ending in FiscalIQ_Demo.html")
    destination.write_text(bundle(), encoding="utf-8")
