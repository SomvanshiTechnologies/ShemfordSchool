"""Split-payment breakdown on the fee receipt (PDF and in-app details)."""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_db")

from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402

from routes import fees  # noqa: E402


def test_split_parts_lists_each_mode_with_a_positive_amount():
    assert fees._split_parts({"cash": 1000, "online": 2000.0}) == [("Cash", 1000.0), ("Online", 2000.0)]
    assert fees._split_parts({"cash": 500, "online": 0, "cheque": "250.50"}) == [("Cash", 500.0), ("Cheque", 250.5)]


def test_split_parts_is_empty_for_non_split_payments():
    assert fees._split_parts(None) == []
    assert fees._split_parts({}) == []
    assert fees._split_parts("cash") == []
    assert fees._split_parts({"cash": "abc"}) == []


def test_split_parts_uses_the_same_labels_as_the_payment_mode_line():
    assert fees._split_parts({"pos_card": 100, "bank_transfer": 50}) == [("POS - Card", 100.0), ("Bank Transfer", 50.0)]


def _draw(split_parts, paid):
    """Draw one receipt copy onto a throwaway page and return its PDF text."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    d = {"payment_id": "REC/1", "print_date": "14-12-2026", "student_name": "A B", "section": "Blue",
         "father_name": "-", "session": "2026-2027", "class_name": "5th", "admission_no": "X/1",
         "rows": [{"fees_type": "Tuition", "fees_code": "Dec", "amount": paid, "fine": 0, "discount": 0, "total": paid}],
         "payment_date": "14-12-2026", "collected_by": "Admin", "grand_total": paid, "paid": paid,
         "in_words": "x", "payment_mode": "Split" if split_parts else "Cash", "status": "Paid",
         "split_parts": split_parts}
    fees._draw_receipt_copy(c, 18, 400, 274, 264, d, "Office Copy")
    c.showPage()
    c.save()
    return buf.getvalue()


def test_receipt_copy_prints_the_per_mode_breakdown_and_total():
    pdf = _draw([("Cash", 1000.0), ("Online", 2000.0)], 3000.0)
    # PDF streams are compressed; assert through the drawing helper's own text instead
    from pypdf import PdfReader
    text = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    assert "Payment Mode : Split" in text
    assert "Cash" in text and "1,000.00" in text and "Online" in text and "2,000.00" in text
    assert "= Total" in text and "3,000.00" in text


def test_receipt_copy_without_a_split_has_no_breakdown_line():
    from pypdf import PdfReader
    text = PdfReader(io.BytesIO(_draw([], 1350.0))).pages[0].extract_text()
    assert "Payment Mode : Cash" in text and "= Total" not in text


def test_split_line_stays_inside_the_box_when_there_are_many_fee_rows():
    """Regression: with many rows the table used to leave no room for the split line, which then fell
    onto / outside the bottom edge of the box."""
    from pypdf import PdfReader

    box_bottom, box_h = 400, 264
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    rows = [{"fees_type": f"Fee {i}", "fees_code": "x", "amount": 100, "fine": 0, "discount": 0, "total": 100}
            for i in range(15)]
    d = {"payment_id": "REC/9", "print_date": "14-12-2026", "student_name": "A B", "section": "Blue",
         "father_name": "-", "session": "2026-2027", "class_name": "5th", "admission_no": "X/1", "rows": rows,
         "payment_date": "14-12-2026", "collected_by": "Admin", "grand_total": 1500, "paid": 1500,
         "in_words": "x", "payment_mode": "Split", "status": "Paid",
         "split_parts": [("Cash", 1000.0), ("Online", 500.0)]}
    fees._draw_receipt_copy(c, 18, box_bottom, 274, box_h, d, "Office Copy")
    c.showPage()
    c.save()

    seen = []
    PdfReader(io.BytesIO(buf.getvalue())).pages[0].extract_text(
        visitor_text=lambda text, cm, tm, fd, fs: seen.append((text, tm[5])) if "= Total" in text else None)
    assert seen, "split breakdown line was not drawn"
    assert all(y >= box_bottom + 3 for _, y in seen), f"split line drawn on/below the box edge: {seen}"


def test_long_fee_names_are_shrunk_to_fit_not_cut_off():
    """Regression: with few rows the receipt is drawn at a larger scale, which made the Fee Type column
    relatively narrow, and 'Caution Deposit (Refundable)' lost its closing bracket."""
    from pypdf import PdfReader

    for width in (274, 310, 330):          # copy width in drawing units (the page width / scale 1.8 is about 310)
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=A4)
        d = {"payment_id": "REC/9", "print_date": "14-12-2026", "student_name": "A B", "section": "Blue",
             "father_name": "-", "session": "2026-2027", "class_name": "5th", "admission_no": "X/1",
             "rows": [{"fees_type": "Caution Deposit (Refundable)", "fees_code": "Caution Deposit", "amount": 1000,
                       "fine": 0, "discount": 0, "total": 1000}],
             "payment_date": "14-12-2026", "collected_by": "Admin", "grand_total": 1000, "paid": 1000,
             "in_words": "x", "payment_mode": "Cash", "status": "Paid", "split_parts": []}
        fees._draw_receipt_copy(c, 18, 400, width, 264, d, "Office Copy")
        c.showPage()
        c.save()
        text = PdfReader(io.BytesIO(buf.getvalue())).pages[0].extract_text()
        assert "Caution Deposit (Refundable)" in text, f"fee name was cut off at width {width}"


def _e(comp, due, desc, month=None, net=100.0):
    return {"fee_component": comp, "due_date": due, "description": desc, "month": month, "net_amount": net}


def test_receipt_rows_are_in_due_date_order_without_changing_the_data():
    entries = [
        _e("e_learning", "2027-01-10", "E-Learning - Jan", "2027-01"),
        _e("tuition", "2026-12-10", "Tuition - Dec", "2026-12"),
        _e("exam_fee", "2026-12-10", "Exam Fee"),
        _e("admission", "2026-12-10", "Admission Fee"),
        _e("tuition", "2027-01-10", "Tuition - Jan", "2027-01"),
        _e("registration", "2026-12-10", "Registration Fee"),
        _e("e_learning", "2026-12-10", "E-Learning - Dec", "2026-12"),
        _e("caution_deposit", "2026-12-10", "Caution Deposit"),
    ]
    before = [dict(e) for e in entries]
    order = [e["description"] for e in fees._receipt_display_order(entries)]
    assert order == ["Registration Fee", "Admission Fee", "Caution Deposit", "Exam Fee", "Tuition - Dec",
                     "E-Learning - Dec", "Tuition - Jan", "E-Learning - Jan"]
    assert entries == before                                   # the input list/records are untouched
    assert sum(e["net_amount"] for e in fees._receipt_display_order(entries)) == sum(e["net_amount"] for e in entries)


def test_receipt_order_tolerates_missing_dates_and_unknown_components():
    out = fees._receipt_display_order([_e("mystery", None, "Z"), _e("tuition", "2026-12-10", "A"), _e("tuition", "", "B")])
    assert out[0]["description"] == "A" and {e["description"] for e in out} == {"A", "B", "Z"}
