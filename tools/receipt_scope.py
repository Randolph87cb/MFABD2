"""Identify ledger blocks that require original accounting evidence."""

from datetime import date


class ReceiptBlocked(RuntimeError):
    prefix = "[receipt_blocked] "

    def __str__(self):
        return self.prefix + super().__str__()


def require_receipt_day(value, current_day):
    """A future receipt can indicate a clock rollback; do not dispatch then."""
    try:
        canonical = date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise ReceiptBlocked(f"invalid receipt date: {value}") from exc
    if canonical != value or value > current_day:
        raise ReceiptBlocked(f"receipt date invalid for game day {current_day}: {value}")
