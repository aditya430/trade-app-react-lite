"""Exchange closures and special sessions only affect analytical coverage."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.services.cash_analysis_calendar import build

IST = ZoneInfo("Asia/Kolkata")


def test_cross_year_closures_and_special_weekend_sessions():
    calendar = build({"2026-01-26"})
    sessions = calendar.sessions(date(2025, 12, 4), date(2026, 12, 3))
    assert date(2025, 12, 25) not in sessions
    assert date(2026, 1, 15) not in sessions  # Later election circular.
    assert date(2026, 2, 1) in sessions  # Budget Sunday is a real session.
    assert date(2026, 11, 8) in sessions  # Muhurat Sunday is a real session.
    assert not calendar.session(date(2026, 11, 10))
    assert calendar.covers(date(2025, 12, 4), date(2026, 12, 3))
    assert not calendar.covers(date(2026, 12, 4), date(2027, 12, 3))


def test_muhurat_is_completed_only_after_its_actual_close():
    calendar = build()
    assert calendar.completed(datetime(2026, 11, 8, 15, 29, tzinfo=IST)) == date(2026, 11, 6)
    assert calendar.completed(datetime(2026, 11, 8, 15, 35, tzinfo=IST)) == date(2026, 11, 8)
    assert calendar.completed(datetime(2025, 10, 21, 14, 44, tzinfo=IST)) == date(2025, 10, 20)
    assert calendar.completed(datetime(2025, 10, 21, 14, 45, tzinfo=IST)) == date(2025, 10, 21)


def test_saved_broker_response_only_verifies_its_fetched_year():
    calendar = build({"2027-01-26"}, {"fetched_at": "2027-01-02T16:00:00+05:30"})
    assert 2027 in calendar.known_years and 2024 not in calendar.known_years
    assert not calendar.session(date(2027, 1, 26))
