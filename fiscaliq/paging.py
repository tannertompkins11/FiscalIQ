"""Reading a paged list whose source breaks ties in an order of its own on every page.

Most USAspending lists are sorted by a value that many rows share. The rows of such a group can change places
between two requests, so a plain reading can return one row twice and never return its neighbour. Row counts
and even totals can still match. The position of each *value* is fixed, though. That is enough to prove what was read.

Two failures are kept apart. A list that moved while it was read raises: nothing is written, and a retry is the
answer. A list that the source cannot show to be complete is reported to the caller, who withholds the record.
"""
from .transport import require

PER_PAGE = 100


def pages(out, url, query, *, limit=PER_PAGE, most=None):
    """Every row of a paged list, with its page and its place on that page."""
    for number in range(1, (most or out.limits["pages"]) + 1):
        body, page = out.post(url, dict(query, limit=limit, page=number))
        rows, meta = body["results"], body["page_metadata"]
        require(meta["page"] == number and isinstance(rows, list) and len(rows) <= limit, "Invalid page")
        require(type(meta["hasNext"]) is bool and (rows or not meta["hasNext"]), "Inconsistent continuation")
        for place, row in enumerate(rows, 1):
            yield row, page, place
        if not meta["hasNext"]:
            return
    raise ValueError("Page budget exceeded; use --resumable for a larger award")


def ordered(out, url, query, value, *, what="Rows", descending=False, limit=PER_PAGE, most=None, stop=None):
    """(rows, settled): every row with its page and place, and whether each is shown to be read exactly once.

    `value` gives what the source sorts by. Rows with None come last and are not settled. Equal values that fit on
    one page were read together. A group that crosses a page boundary is read again with a page size that holds it
    whole. Some groups fit no page size, above all large ones, and cannot be settled this way. `stop` ends the reading at the first value
    it accepts, without asking for another page.
    """
    found, values, whole = [], [], True
    for row, page, place in pages(out, url, query, limit=limit, most=most):
        require(place == len(found) % limit + 1, "A page before the last was not full")
        found.append((row, page, place))
        values.append(value(row))
        if stop and stop(values[-1]):
            whole = False
            break
    count = next((n for n, v in enumerate(values) if v is None), len(values))
    require(all(v is None for v in values[count:]) and all(a >= b if descending else a <= b for a, b in zip(values[:count], values[1:count])),
            f"{what} are out of order")  # Rows moved between pages while reading.
    first, settled = 0, True
    for end in range(1, count + 1):
        if end < count and values[end] == values[first]:
            continue
        if first // limit != (end - 1) // limit and not (stop and stop(values[first])):
            size = next((n for n in range(limit, end - first - 1, -1) if first // n == (end - 1) // n), None)
            if size is None:
                settled = False
            else:
                number = first // size + 1
                body, page = out.post(url, dict(query, limit=size, page=number))
                meta, again = body["page_metadata"], [value(r) for r in body["results"]]
                require(meta["page"] == number, "Invalid page")
                known = values[(number - 1) * size:number * size]
                # After an early stop the list goes on beyond what was read, so only the known part is compared.
                same = again == known and meta["hasNext"] is (number * size < len(values)) if whole else again[:len(known)] == known
                require(same, f"{what} changed while reading")
                found[first:end] = [(body["results"][n % size], page, n % size + 1) for n in range(first, end)]
        first = end
    return found, settled
