import pytest

from redmine_mcp_compact import lookup
from redmine_mcp_compact.lookup import Refusal


@pytest.mark.parametrize(
    "given, expected",
    [
        (1.5, 1.5),
        (2, 2),
        ("1,5", 1.5),
        ("1.5h", 1.5),
        ("1:30", 1.5),
        ("1h 30m", 1.5),
        ("90m", 1.5),
        ("45 min", 0.75),
        ("2 Stunden", 2),
    ],
)
def test_hours(given, expected):
    assert lookup.hours(given) == expected


@pytest.mark.parametrize("given", ["", "abc", 0, -1, 25, "90", "1:75"])
def test_hours_refused(given):
    with pytest.raises(Refusal):
        lookup.hours(given)


def test_date():
    assert lookup.date("2026-01-02") == "2026-01-02"
    assert lookup.date("2.1.2026") == "2026-01-02"
    with pytest.raises(Refusal):
        lookup.date("tomorrow")
