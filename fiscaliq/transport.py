"""Bounded, credential-safe access to official APIs and law text, with a provenance entry per response."""
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from http.client import HTTPException
import json
import os
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_BYTES = 8_000_000
# host: (header, value prefix, environment variable, minimum seconds between requests)
HOSTS = {
    "lda.gov": ("Authorization", "Token ", "LDA_API_KEY", 4.1),  # 15 per minute without a key
    "api.open.fec.gov": ("X-Api-Key", "", "FEC_API_KEY", 0.5),
    "api.congress.gov": ("X-Api-Key", "", "CONGRESS_API_KEY", 0.8),
    "api.usaspending.gov": (None, "", None, 0.2),  # No key exists for this API.
    "www.govinfo.gov": (None, "", None, 1.0),  # Enacted law text only.
}


class SourceError(ValueError):
    """The source was unavailable or its response broke the expected contract."""


def require(condition, reason):
    if not condition:
        raise SourceError(reason)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # A redirect could carry the credential header to another host.


class HttpTransport:
    """Read allowlisted hosts. A body is sent as a JSON POST query. Keys travel in headers, never in URLs, logs or errors."""

    def __init__(self, attempts=4, sleep=time.sleep, clock=time.monotonic, opener=None, timeout=30):
        self.attempts, self.sleep, self.clock = attempts, sleep, clock
        self.open = opener or build_opener(_NoRedirect).open
        self.last, self.timeout = {}, timeout

    def __call__(self, url, body=None):
        parts = urlsplit(url)
        require(parts.scheme == "https" and parts.netloc in HOSTS, "Host is not an allowlisted source")
        header, prefix, variable, interval = HOSTS[parts.netloc]
        headers = {"Accept": "text/html" if parts.netloc == "www.govinfo.gov" else "application/json", "User-Agent": "FiscalIQ-research"}
        data = None if body is None else json.dumps(body).encode()
        if data:
            headers["Content-Type"] = "application/json"
        if key := variable and os.environ.get(variable):
            headers[header] = prefix + key
        for attempt in range(1, self.attempts + 1):
            wait = self.last.get(parts.netloc, -interval) + interval - self.clock()
            if wait > 0:
                self.sleep(wait)
            self.last[parts.netloc] = self.clock()
            try:
                with self.open(Request(url, data=data, headers=headers), timeout=self.timeout) as response:
                    return response.read(MAX_BYTES + 1)
            except HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504) or attempt == self.attempts:
                    raise SourceError(f"{parts.netloc} returned HTTP {exc.code}") from None
                after = exc.headers.get("Retry-After", "") if exc.headers else ""
                delay = int(after) if after.isdigit() else 2 ** attempt
            except (OSError, HTTPException) as exc:  # Includes URLError, timeouts and a connection cut off mid-body.
                if attempt == self.attempts:
                    raise SourceError(f"{parts.netloc} unreachable ({type(exc).__name__})") from None
                delay = 2 ** attempt
            require(delay <= 120, f"{parts.netloc} asked for a {delay}s pause; try again later")
            self.sleep(delay)


class Capture:
    """Collects projected records, the pages they came from and counts of what was left out."""
    limits = dict(pages=10, awards=120, account_years=60)

    def __init__(self, source, scope, transport):
        self.source, self.scope, self.transport = source, scope, transport
        self.pages, self.records, self.excluded, self.withheld = [], [], {}, []

    def get(self, base, params=()):
        params = list(params.items()) if isinstance(params, dict) else list(params)
        url = base + ("?" + urlencode(params) if params else "")
        return self._read(url)

    def post(self, url, query):
        """A read-only search whose parameters travel in the body. The body is kept as provenance."""
        return self._read(url, query)

    def get_text(self, url):
        """A page of official text. Its bytes are hashed as received."""
        raw = self.transport(url)
        require(len(raw) <= MAX_BYTES, "Response too large")
        try:
            body = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise SourceError("Response is not UTF-8 text") from None
        return body, self._record(url, raw)

    def _record(self, url, raw, query=None):
        self.pages.append(dict(public_url=url, retrieved_at=datetime.now(timezone.utc).isoformat(),
                               payload_sha256=sha256(raw).hexdigest(),
                               **({} if query is None else dict(request=query))))
        return len(self.pages) - 1

    def _read(self, url, query=None):
        raw = self.transport(url) if query is None else self.transport(url, query)
        require(len(raw) <= MAX_BYTES, "Response too large")
        try:
            body = json.loads(raw, parse_float=Decimal)
        except ValueError:
            raise SourceError("Response is not JSON") from None
        require(isinstance(body, dict), "Expected a response object")
        return body, self._record(url, raw, query)

    def add(self, kind, native_id, page, fields, version=None, line_sources=None):
        """`version` is the source's own update time for this record, where it publishes one."""
        self.records.append(dict(type=kind, native_id=native_id, page=page, fields=fields,
                                 **({"source_version": version} if version else {}),
                                 **({} if line_sources is None else {"line_sources": line_sources})))

    def skip(self, reason):
        self.excluded[reason] = self.excluded.get(reason, 0) + 1

    def withhold(self, kind, native_id, reason):
        """The source answered, but not in a way that supports this record. Kept by name, so that a stored
        version of it is not taken for current. Dated by the last response read for it."""
        self.skip(reason)
        self.withheld.append(dict(type=kind, native_id=native_id, reason=reason, page=len(self.pages) - 1))

    def result(self):
        return dict(status="unreviewed", source=self.source, scope=self.scope, pages=self.pages,
                    records=self.records, excluded=self.excluded, withheld=self.withheld)


def money(value):
    """Exact cents as text. Floats and exponents never reach the database."""
    require(value is not None and not isinstance(value, (bool, float)), "Invalid amount")
    try:
        amount = Decimal(value)
    except ArithmeticError:
        raise SourceError("Invalid amount") from None
    require(amount.is_finite() and abs(amount) < 10 ** 16 and amount == round(amount, 2), "Invalid amount")
    return format(amount, ".2f")


def text(value, reason="Missing required value"):
    require(isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip(), reason)
    return " ".join(str(value).split())
