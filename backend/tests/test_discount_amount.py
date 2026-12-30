"""Fixed-rupee discount: comes off the earliest dues first, never below zero, sibling discount kept."""
import asyncio
import pytest
from fastapi import HTTPException

from routes import fees


class _Cursor:
    def __init__(self, rows): self.rows = rows
    def sort(self, *a, **k): return self
    async def to_list(self, n): return list(self.rows)


class _Ledger:
    def __init__(self, rows): self.rows = rows; self.ops = []
    def find(self, q, proj=None): return _Cursor(self.rows)
    async def bulk_write(self, ops): self.ops = ops


class _Db:
    def __init__(self, rows): self.student_ledger = _Ledger(rows)


def _entry(i, comp, gross, due, **kw):
    return {"ledger_id": f"l{i}", "fee_component": comp, "gross_amount": gross, "due_date": due, "month": "", "status": "pending",
            "concession_amount": 0, "late_fee_applied": 0, "amount_paid": 0, **kw}


async def _noop_audit(*a, **k): return None


def _run(rows, amount, strict=True, monkeypatch=None):
    monkeypatch.setattr(fees, "db", _Db(rows))
    monkeypatch.setattr(fees, "create_audit_log", _noop_audit)
    cat = {"name": "Merit", "category_id": "c1", "counts_as_sibling": False}
    n = asyncio.run(fees.apply_concession_to_student("s1", amount, "test", cat, {}, strict=strict))
    return n, {op._filter["ledger_id"]: op._doc["$set"] for op in fees.db.student_ledger.ops}


def test_amount_comes_off_earliest_dues_first(monkeypatch):
    rows = [_entry(1, "registration", 500, "2026-12-10"), _entry(2, "admission", 2500, "2026-12-10"),
            _entry(3, "tuition", 1350, "2027-01-10")]
    _, out = _run(rows, 1000, monkeypatch=monkeypatch)
    assert out["l1"]["concession_amount"] == 500 and out["l1"]["net_amount"] == 0
    assert out["l2"]["concession_amount"] == 500 and out["l2"]["net_amount"] == 2000
    assert out["l3"]["concession_amount"] == 0 and out["l3"]["net_amount"] == 1350
    assert sum(v["net_amount"] for v in out.values()) == 4350 - 1000


def test_total_payable_is_total_minus_discount(monkeypatch):
    rows = [_entry(i, "tuition", 1000, f"2027-0{i}-10") for i in range(1, 6)]
    _, out = _run(rows, 2000, monkeypatch=monkeypatch)
    assert sum(v["net_amount"] for v in out.values()) == 3000


def test_existing_sibling_discount_is_kept(monkeypatch):
    rows = [_entry(1, "admission", 2500, "2026-12-10", concession_amount=1250, concession_reason="Sibling discount")]
    _, out = _run(rows, 250, monkeypatch=monkeypatch)
    assert out["l1"]["concession_amount"] == 1500 and out["l1"]["net_amount"] == 1000


def test_more_than_unpaid_is_refused_for_the_form_but_capped_at_admission(monkeypatch):
    rows = [_entry(1, "admission", 2500, "2026-12-10")]
    with pytest.raises(HTTPException) as e:
        _run(rows, 9999, monkeypatch=monkeypatch)
    assert e.value.status_code == 400
    _, out = _run(rows, 9999, strict=False, monkeypatch=monkeypatch)
    assert out["l1"]["net_amount"] == 0


def test_fee_discounted_to_zero_is_marked_waived_not_left_overdue(monkeypatch):
    rows = [_entry(1, "registration", 500, "2026-12-10", status="overdue"), _entry(2, "admission", 2500, "2026-12-10")]
    _, out = _run(rows, 700, monkeypatch=monkeypatch)
    assert out["l1"]["net_amount"] == 0 and out["l1"]["status"] == "waived" and out["l1"]["concession_waived"] is True
    assert "status" not in out["l2"]


def test_smaller_discount_restores_a_fee_the_earlier_discount_waived(monkeypatch):
    rows = [_entry(1, "registration", 500, "2026-12-10", status="waived", concession_waived=True, concession_amount=500,
                   concession_reason="old")]
    _, out = _run(rows, 100, monkeypatch=monkeypatch)
    assert out["l1"]["net_amount"] == 400 and out["l1"]["status"] == "pending" and out["l1"]["concession_waived"] is False
