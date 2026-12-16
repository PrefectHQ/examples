"""The same local deliveries feed both orchestrators."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

INBOX = Path(__file__).parent / "inbox"
START = date(2026, 1, 1)


def previous_day(scheduled_time: datetime) -> date:
    return scheduled_time.astimezone(UTC).date() - timedelta(days=1)


def delivery(day: date) -> Path:
    return INBOX / f"orders-{day}.txt"


def delivered_days():
    today = datetime.now(UTC).date()
    for path in sorted(INBOX.glob("orders-*.txt")):
        try:
            day = date.fromisoformat(path.stem.removeprefix("orders-"))
        except ValueError:
            continue
        if START <= day < today and path == delivery(day) and path.is_file():
            yield day


def count_orders(day: date) -> int:
    return len(delivery(day).read_text().splitlines())
