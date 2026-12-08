"""Pagination normaliser.

The contract returns {items, total, page, page_size} on every list
endpoint. Dograh list responses vary (runs/total_count/page/limit,
plain campaigns list, documents/total/limit/offset), so each route
normalises through here.
"""

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100


def parse_page_params(page: int | None, page_size: int | None) -> tuple[int, int]:
    """Clamp page and page_size to the contract ranges."""
    page = page or 1
    page_size = page_size or DEFAULT_PAGE_SIZE
    if page < 1:
        page = 1
    if page_size < 1:
        page_size = 1
    if page_size > MAX_PAGE_SIZE:
        page_size = MAX_PAGE_SIZE
    return page, page_size


def paginate(items: list, total: int, page: int, page_size: int) -> dict:
    """Build the contract list envelope from an already sliced page."""
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def slice_page(all_items: list, page: int, page_size: int) -> dict:
    """Slice a full in-memory list into the contract envelope."""
    total = len(all_items)
    start = (page - 1) * page_size
    end = start + page_size
    return paginate(all_items[start:end], total, page, page_size)


def from_dograh_runs(payload: dict, page: int, page_size: int) -> dict:
    """Normalise the Dograh usage-runs shape {runs, total_count, ...}."""
    return paginate(
        payload.get("runs", []),
        int(payload.get("total_count", len(payload.get("runs", [])))),
        page,
        page_size,
    )
