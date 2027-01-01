"""Reading a paged list whose source breaks ties in an order of its own on every page.

Most USAspending lists are sorted by a value that many rows share. The rows of such a group can change places
between two requests, so a plain reading can return one row twice and never return its neighbour. Row counts
and even totals can still match. The position of each *value* is fixed, though. That is enough to prove what was read.

Two failures are kept apart. A list that moved while it was read raises: nothing is written, and a retry is the
answer. A list that the source cannot show to be complete is reported to the caller, who withholds the record.
"""
from collections import Counter
from itertools import groupby

from .transport import require

PER_PAGE = 100


def _blocks(out, url, query, limit, most):
    for number in range(1, (most or out.limits["pages"]) + 1):
        body, page = out.post(url, dict(query, limit=limit, page=number))
        rows, meta = body["results"], body["page_metadata"]
        require(type(meta["page"]) is int and meta["page"] == number and isinstance(rows, list) and len(rows) <= limit, "Invalid page")
        require(type(meta["hasNext"]) is bool and (rows or not meta["hasNext"]), "Inconsistent continuation")
        require(number == 1 or rows, "Empty continuation page")
        require(not meta["hasNext"] or len(rows) == limit, "A page before the last was not full")
        yield rows, page, meta["hasNext"]
        if not meta["hasNext"]:
            return
    raise ValueError("Page budget exceeded; use --resumable for a larger award")


def pages(out, url, query, *, limit=PER_PAGE, most=None):
    """Every row of a paged list, with its page and its place on that page."""
    for rows, page, _ in _blocks(out, url, query, limit, most):
        for place, row in enumerate(rows, 1):
            yield row, page, place


def covers(found, rows, identity):
    """A complete reading must contain every observation from each original page.

    Ties can repeat across pages. Only multiplicity within a page is a lower bound.
    """
    counts = Counter(map(identity, rows))
    for _, block in groupby(found, key=lambda item: item[1]):
        observed = Counter(identity(row) for row, _, _ in block)
        if any(counts[key] < n for key, n in observed.items()):
            return False
    return True


def ordered(out, url, query, value, *, what="Rows", descending=False, limit=PER_PAGE, most=None, stop=None, identity=None):
    """(rows, settled): every row with its page and place, and whether each is shown to be read exactly once.

    `value` gives what the source sorts by. Rows with None come last and are not settled. Equal values that fit on
    one page were read together. A group that crosses a page boundary is read again with a page size that holds it
    whole. Some groups fit no page size and cannot be settled this way. When supplied, `identity` checks
    observed rows against the complete group. `stop` ends the returned prefix at the first value it accepts.
    We still check the rest of that page without asking for another page of older rows.
    """
    found, values, cutoff = [], [], None
    for rows, page, more in _blocks(out, url, query, limit, most):
        for place, row in enumerate(rows, 1):
            found.append((row, page, place))
            values.append(value(row))
            if cutoff is None and stop and stop(values[-1]):
                cutoff = len(values)
        if cutoff is not None:
            break  # Validate the entire fetched page, including the tail beyond the cutoff.
    count = next((n for n, v in enumerate(values) if v is None), len(values))
    require(all(v is None for v in values[count:]) and all(a >= b if descending else a <= b for a, b in zip(values[:count], values[1:count])),
            f"{what} are out of order")  # Rows moved between pages while reading.
    if cutoff is not None:
        count = min(count, cutoff - 1)
    first, settled = 0, True
    for end in range(1, count + 1):
        if end < count and values[end] == values[first]:
            continue
        if first // limit != (end - 1) // limit:
            size = next((n for n in range(limit, end - first - 1, -1) if first // n == (end - 1) // n), None)
            if size is None:
                settled = False
            else:
                number = first // size + 1
                body, page = out.post(url, dict(query, limit=size, page=number))
                meta, rows = body["page_metadata"], body["results"]
                require(type(meta["page"]) is int and meta["page"] == number and isinstance(rows, list), "Invalid page")
                # A smaller page spanning a boundary ends no later than the next original
                # page. Even at cutoff we know the full slice and whether more rows follow.
                known = values[(number - 1) * size:number * size]
                require([value(r) for r in rows] == known and meta["hasNext"] is (more or number * size < len(values)),
                        f"{what} changed while reading")
                replacement = [(rows[n % size], page, n % size + 1) for n in range(first, end)]
                if identity:
                    require(covers(found[first:end], (r for r, _, _ in replacement), identity), f"{what} changed while reading")
                found[first:end] = replacement
        first = end
    return found[:cutoff], settled
