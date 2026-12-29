"""Stand-in for the Python function behind an employee's Time Off tab."""

_DAYS_LEFT = {"chris": 3, "sam": 12}


def vacation_days_left(employee_id: str) -> int | None:
    """Return the employee's remaining workdays, or None for an unknown employee."""
    return _DAYS_LEFT.get(employee_id)
