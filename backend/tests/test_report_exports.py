"""Fee report accuracy: instalment payments counted once, and Excel/PDF exports are summable with a totals row."""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_db")

import pytest  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from routes import fees  # noqa: E402


def test_each_payment_counts_only_its_own_share_of_a_fee_paid_in_instalments():
    entry = {"net_amount": 1350.0, "payment_allocations": [
        {"payment_id": "pay_1", "amount": 500.0}, {"payment_id": "pay_2", "amount": 850.0}]}
    assert fees._collected_by_payment(entry, "pay_1") == 500.0
    assert fees._collected_by_payment(entry, "pay_2") == 850.0
    # across both payments the fee adds up to what was paid, not twice its price
    assert fees._collected_by_payment(entry, "pay_1") + fees._collected_by_payment(entry, "pay_2") == 1350.0


def test_older_fees_without_allocations_fall_back_to_the_net_amount():
    assert fees._collected_by_payment({"net_amount": 2500.0}, "pay_x") == 2500.0


COLUMNS = [("Admission No", "admission_number", fees._fmt_str, "L"), ("Total Paid (Rs.)", "total_collected", fees._fmt_inr, "R")]
ROWS = [{"admission_number": "A1", "total_collected": 500.0}, {"admission_number": "A2", "total_collected": 1350.5}]


def test_excel_amounts_are_numbers_and_end_with_a_total():
    ws = load_workbook(io.BytesIO(fees._build_excel("T", COLUMNS, ROWS).getvalue())).active
    data = [r for r in ws.iter_rows(min_row=4, values_only=True) if any(v is not None for v in r)]
    assert [r[1] for r in data[:2]] == [500.0, 1350.5]                      # numbers, not "Rs.500.00" text
    assert data[-1][0] == "TOTAL" and data[-1][1] == 1850.5


def test_pdf_has_a_total_line_for_all_rows_even_when_the_listing_is_capped(monkeypatch):
    fitz = pytest.importorskip("pymupdf")  # dev-only dependency
    monkeypatch.setattr(fees, "PDF_ROW_CAP", 1)
    pdf = fees._build_pdf("T", COLUMNS, ROWS).getvalue()
    text = " ".join(p.get_text() for p in fitz.open(stream=pdf, filetype="pdf"))
    assert "TOTAL" in text and "1,850.50" in text                           # sums both rows, not just the 1 shown


def test_sibling_and_other_discounts_never_count_the_same_rupee_twice():
    split = fees._split_concession
    assert split({"concession_amount": 1000, "concession_reason": "Sibling discount (Rs.1000.0)"}) == (1000.0, 0.0, "")
    assert split({"concession_amount": 405, "concession_reason": "Sibling discount (Rs.300.0) + Merit scholarship"}) == (300.0, 105.0, "Merit scholarship")
    assert split({"concession_amount": 337.5, "concession_reason": "Staff ward"}) == (0.0, 337.5, "Staff ward")
    assert split({"concession_amount": 0, "concession_reason": "Sibling discount (Rs.0)"}) == (0.0, 0.0, "")
    for e in ({"concession_amount": 405, "concession_reason": "Sibling discount (Rs.300.0) + Merit"}, {"concession_amount": 80, "concession_reason": "Staff"}):
        sib, other, _ = split(e)
        assert round(sib + other, 2) == e["concession_amount"]          # the two reports always add up to the discount given


def test_a_concession_in_a_counts_as_sibling_category_is_reported_as_sibling_not_other():
    manual_sibling = {"concession_amount": 202.5, "concession_reason": "Manual sibling concession", "concession_category": "Sibling",
                      "concession_category_sibling": True}
    assert fees._split_concession(manual_sibling)[:2] == (202.5, 0.0)
    merit = {"concession_amount": 270.0, "concession_reason": "Topper award", "concession_category": "Merit", "concession_category_sibling": False}
    assert fees._split_concession(merit)[:2] == (0.0, 270.0)
    # stacked on the automatic sibling discount, a Merit concession keeps only its own part as "other"
    stacked = {"concession_amount": 405.0, "concession_reason": "Sibling discount (Rs.300.0) + Merit scholarship", "concession_category": "Merit",
               "concession_category_sibling": False}
    assert fees._split_concession(stacked)[:2] == (300.0, 105.0)


def test_applied_date_uses_the_recorded_date_and_says_when_it_had_to_fall_back():
    assert fees._applied_on({"concession_applied_at": "2026-12-15T06:29:04+00:00", "created_at": "2026-12-01T00:00:00+00:00"}) == ("2026-12-15", "recorded")
    assert fees._applied_on({"created_at": "2026-12-01T10:00:00+00:00"}) == ("2026-12-01", "fee created")   # older entry: nothing recorded
    assert fees._applied_on({}) == ("", "")                                                                   # never guess a date


def test_new_discounted_fee_entries_are_stamped_with_when_the_discount_was_applied():
    from models import StudentLedgerEntry
    kw = dict(student_id="s", class_name="5th", academic_year="2026-2027", fee_component="tuition", fee_type="monthly",
              description="d", gross_amount=1350, net_amount=1050, due_date="2026-12-10")
    assert StudentLedgerEntry(concession_amount=300, concession_reason="Sibling discount (Rs.300)", **kw).concession_applied_at
    assert StudentLedgerEntry(**{**kw, "net_amount": 1350}).concession_applied_at is None      # no discount, no date
