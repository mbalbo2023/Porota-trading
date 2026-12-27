"""Read-only book identity, freshness and depth verification."""
from .common import stamp, number, identity

def usable_book(book, at, *, max_age_seconds=120, minimum_depth=0):
    try:
        identity(book)
        now, received, sourced = stamp(at), stamp(book["observed_at"]), stamp(book["book_at"])
        if not sourced <= received <= now:
            return "future_quote"
        if (now - received).total_seconds() > max_age_seconds:
            return "stale_quote"
        if (now - sourced).total_seconds() > max_age_seconds:
            return "stale_book"
        bid, ask = number(book["bid"], positive=True), number(book["ask"], positive=True)
        if ask < bid:
            return "crossed_book"
        if number(book["bid_size"], nonnegative=True) < number(minimum_depth, nonnegative=True):
            return "insufficient_depth"
        if not book.get("source", book.get("metadata_source")):
            return "source_unavailable"
    except (ValueError, TypeError, KeyError):
        return "invalid_quote"
    return ""
