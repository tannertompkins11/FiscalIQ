"""Captures too large for one sitting. Each accepted response is saved, so a later session goes on from there.

The journal stands between the connector and the source. On a new session the connector runs again from
the start and reads saved responses back in the same order, so every check covers every page, old and new.
Only the fields a connector uses are saved, never a raw response. Nothing can be loaded until the whole
capture finishes: an unfinished journal is not a capture and the loader refuses it.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

from . import db
from .transport import Capture, SourceError, require

FORMAT = 1


class Paused(Exception):
    """This session used up its requests. Everything read so far is saved."""


class SourceChanged(SourceError):
    """A response differs from the one saved earlier, so the saved pages no longer describe one state."""


def _text(value):
    return json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))


def _lock(file):
    if fcntl:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:
        file.seek(2 ** 40)  # Windows locks a range, so take one byte far beyond the content.
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        file.seek(0)


def _now():
    return datetime.now(timezone.utc).isoformat()


class JournaledCapture(Capture):
    limits = dict(pages=500, awards=2000, account_years=1000)

    def __init__(self, source, scope, transport, *, path, keep, budget):
        super().__init__(source, scope, transport)
        self.path, self.keep, self.budget = Path(path).resolve(), keep, budget
        require(budget >= 1, "Allow at least one request")
        if self.path.is_relative_to(db.SQL.parent):
            raise ValueError("Use a private directory outside the repository")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.file = os.fdopen(os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600), "r+b")
        try:
            _lock(self.file)
        except OSError:
            self.file.close()
            raise SourceError("Another session is using this journal") from None
        try:
            self._load()
        except BaseException:
            self.close()
            raise
        self.at = self.spent = 0
        self.rechecked = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.file.close()

    def _load(self):
        self.saved, self.sessions, self.chain = [], 0, ""
        raw = self.file.read()
        whole = raw[:raw.rfind(b"\n") + 1]  # A crash while writing can leave half a line at the end, never elsewhere.
        entries = []
        for line in whole.splitlines():
            try:
                entry = json.loads(line)
                chain = entry.pop("chain")
            except (ValueError, KeyError, AttributeError, TypeError):
                raise SourceError("The journal is damaged; start again") from None
            self.chain = sha256((self.chain + _text(entry)).encode()).hexdigest()
            require(chain == self.chain, "The journal is damaged; start again")
            entries.append(entry)
        self.file.seek(len(whole))
        self.file.truncate()
        header = dict(kind="fiscaliq-journal", format=FORMAT, source=self.source, scope=json.loads(_text(self.scope)))
        if entries:
            require(entries[0] == header, "The journal belongs to another capture")
        else:
            self._append(header)
        self.saved = [e for e in entries if e["kind"] == "response"]
        # A recheck counts only if it came after the last response was saved.
        last = max((n for n, e in enumerate(entries) if e["kind"] == "response"), default=0)
        self.checks = {e["response"]: e["checked_at"] for e in entries[last:] if e["kind"] == "recheck"}
        self.sessions = sum(e["kind"] == "session" for e in entries) + 1
        self._append(dict(kind="session", started_at=_now()))

    def _append(self, entry):
        self.chain = sha256((self.chain + _text(entry)).encode()).hexdigest()
        self.file.write(_text(dict(entry, chain=self.chain)).encode() + b"\n")
        self.file.flush()
        os.fsync(self.file.fileno())

    def _fetch(self, url, query):
        """One live response, cut down to the kept fields, and its provenance. Nothing is added to the capture."""
        probe = Capture(self.source, self.scope, self.transport)
        body, _ = probe._read(url, query)
        try:
            kept = self.keep(url, body)
        except (KeyError, TypeError, AttributeError):
            raise SourceError("Response broke the expected contract") from None
        return json.loads(_text(kept)), probe.pages[0]

    def _again(self, entry):
        """The source must still give what was saved. Payload hashes may differ in fields that are not kept."""
        body, page = self._fetch(entry["page"]["public_url"], entry["page"].get("request"))
        if body != entry["body"]:
            raise SourceChanged("The source changed since these pages were saved; start again")
        self.rechecked = page["retrieved_at"]

    def _pause(self):
        done = f", {len(self.checks)} checked again" if self.checks else ""
        raise Paused(f"{len(self.saved)} responses saved in {self.sessions} sessions{done}")

    def _read(self, url, query=None):
        if self.at < len(self.saved):
            entry = self.saved[self.at]
            require((entry["page"]["public_url"], entry["page"].get("request")) == (url, query and json.loads(_text(query))),
                    "The journal does not match this capture; start again")
        else:
            if self.saved and self.sessions > 1 and not self.rechecked:
                self._again(self.saved[-1])  # Fail before spending a session on pages that will not fit.
            if self.spent == self.budget:
                self._pause()
            body, page = self._fetch(url, query)
            self.spent += 1
            entry = dict(kind="response", page=page, body=body)
            self._append(entry)
            self.saved.append(entry)
        self.at += 1
        self.pages.append(dict(entry["page"]))
        return json.loads(_text(entry["body"])), len(self.pages) - 1

    def result(self):
        """Finish only if the source still shows the same single responses and the same ends of every list.

        These requests count against the budget too, and each one passed is saved."""
        require(self.at == len(self.saved), "The journal holds responses this capture did not use; start again")
        ends = {}
        for number, entry in enumerate(self.saved):
            request = entry["page"].get("request")
            listing = _text([entry["page"]["public_url"], {k: v for k, v in (request or {}).items() if k != "page"}])
            ends[listing] = ends.get(listing, (number,))[0], number
        wanted = sorted({n for pair in ends.values() for n in pair})
        for number in wanted:
            if number in self.checks:
                continue
            if self.spent == self.budget:
                self._pause()
            self._again(self.saved[number])
            self.spent += 1
            self.checks[number] = self.rechecked
            self._append(dict(kind="recheck", response=number, checked_at=self.rechecked))
        return dict(super().result(), checks=dict(sessions=self.sessions, responses=len(self.saved), rechecked=len(wanted),
                                                 first_recheck=min(self.checks[n] for n in wanted), finished_at=_now()))
