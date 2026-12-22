"""Daily fine rules: Rs./day after the due date (no maximum), accrual from go-live for old dues."""
from datetime import date

from fine_engine import compute_fine, fine_days

ON = {"enabled": True, "rate_per_day": 50.0, "go_live_date": "2026-01-01"}


def _entry(due="2026-12-10", gross=3000, conc=0):
    return {"due_date": due, "gross_amount": gross, "concession_amount": conc}


def test_no_fine_on_or_before_the_due_date():
    assert compute_fine(_entry(), ON, date(2026, 12, 9)) == 0
    assert compute_fine(_entry(), ON, date(2026, 12, 10)) == 0


def test_50_on_the_11th_then_100_on_the_12th():
    assert compute_fine(_entry(), ON, date(2026, 12, 11)) == 50      # 11 Dec 2026 is a Friday
    assert compute_fine(_entry(), ON, date(2026, 12, 12)) == 100     # Saturday
    assert compute_fine(_entry(), ON, date(2026, 12, 14)) == 150     # Sunday the 13th does not count


def test_sundays_and_holidays_do_not_count():
    assert fine_days(date(2026, 12, 10), date(2026, 12, 20)) == 8                 # 11..20 minus Sundays 13th and 20th
    assert fine_days(date(2026, 12, 10), date(2026, 12, 20), {"2026-12-15", "2026-12-17"}) == 6
    assert compute_fine(_entry(), ON, date(2026, 12, 20), {"2026-12-15"}) == 350
    assert compute_fine(_entry(), ON, date(2026, 12, 13)) == 100                  # a Sunday adds nothing


def test_no_maximum_the_fine_keeps_growing_until_paid():
    d = date(2027, 6, 1)
    assert compute_fine(_entry(gross=3000), ON, d) == 50 * fine_days(date(2026, 12, 10), d)
    assert compute_fine(_entry(gross=120), ON, date(2026, 12, 30)) == 850         # 17 fine days: more than the fee itself


def test_fees_already_overdue_are_fined_from_their_own_due_date():
    on = {**ON, "go_live_date": "2026-12-16"}                                       # go-live no longer shifts the start
    assert compute_fine(_entry(due="2026-11-10"), on, date(2026, 12, 16)) == 50 * fine_days(date(2026, 11, 10), date(2026, 12, 16))
    assert compute_fine(_entry(due="2027-01-10"), on, date(2027, 1, 11)) == 50    # 11 Jan 2027 is a Monday


def test_disabled_means_no_fine():
    assert compute_fine(_entry(), {**ON, "enabled": False}, date(2026, 12, 30)) == 0
