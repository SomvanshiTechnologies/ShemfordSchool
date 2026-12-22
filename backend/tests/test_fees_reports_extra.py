"""Helpers behind the extra fee reports (online share of a payment, statement title)."""
from routes.fees_reports_extra import _online_part, _student_title, _is_online_method


def test_online_methods():
    assert _is_online_method("online") and _is_online_method("pos_card") and _is_online_method("POS_UPI")
    assert not _is_online_method("cash") and not _is_online_method("cheque") and not _is_online_method(None)


def test_online_part_of_payments():
    assert _online_part({"payment_method": "online", "amount": 5000}) == 5000
    assert _online_part({"payment_method": "cash", "amount": 5000}) == 0
    # a split payment counts only its online share
    assert _online_part({"payment_method": "split", "amount": 5000,
                         "split_payments": {"cash": 2000, "online": 2500, "pos_card": 500}}) == 3000
    assert _online_part({"payment_method": "split", "amount": 900, "split_payments": {"cash": 900}}) == 0


def test_statement_title_names_the_student():
    rows = [{"student_name": "Asha Rao", "admission_number": "SFS2026/0001", "class_section": "5th (Blue)"}]
    assert _student_title("Fees Statement", rows) == "Fees Statement — Asha Rao (SFS2026/0001), 5th (Blue)"
    assert _student_title("Fees Statement", []) == "Fees Statement"
