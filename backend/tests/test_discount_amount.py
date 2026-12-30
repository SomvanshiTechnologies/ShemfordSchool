"""Standing monthly discount: the same rupee amount comes off EVERY unpaid monthly fee, never below zero, sibling discount kept."""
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


class _Students:
    def __init__(self): self.updates = []
    async def update_one(self, f, u): self.updates.append((f, u))


class _Db:
    def __init__(self, rows): self.student_ledger = _Ledger(rows); self.students = _Students()


def _entry(i, gross, **kw):
    return {"ledger_id": f"l{i}", "fee_component": "tuition", "fee_type": "monthly", "gross_amount": gross, "due_date": f"2027-0{i}-10",
            "month": f"2027-0{i}", "status": "pending", "concession_amount": 0, "late_fee_applied": 0, "amount_paid": 0, **kw}


async def _noop_audit(*a, **k): return None


def _run(rows, amount, strict=True, monkeypatch=None):
    monkeypatch.setattr(fees, "db", _Db(rows))
    monkeypatch.setattr(fees, "create_audit_log", _noop_audit)
    cat = {"name": "Merit", "category_id": "c1", "counts_as_sibling": False}
    n = asyncio.run(fees.apply_concession_to_student("s1", amount, "test", cat, {}, strict=strict))
    return n, {op._filter["ledger_id"]: op._doc["$set"] for op in fees.db.student_ledger.ops}


def test_same_amount_comes_off_every_month(monkeypatch):
    rows = [_entry(i, 1500) for i in range(1, 6)]
    n, out = _run(rows, 200, monkeypatch=monkeypatch)
    assert n == 5
    assert all(v["concession_amount"] == 200 and v["net_amount"] == 1300 for v in out.values())
    assert sum(v["net_amount"] for v in out.values()) == 5 * 1500 - 5 * 200


def test_discount_is_remembered_on_the_student_for_later_months(monkeypatch):
    rows = [_entry(1, 1500)]
    _run(rows, 200, monkeypatch=monkeypatch)
    f, u = fees.db.students.updates[0]
    assert f == {"student_id": "s1"} and u["$set"]["fee_discounts.tuition"]["amount"] == 200


def test_existing_sibling_discount_is_kept(monkeypatch):
    rows = [_entry(1, 1500, concession_amount=165, concession_reason="Sibling discount (Rs.165)")]
    _, out = _run(rows, 200, monkeypatch=monkeypatch)
    assert out["l1"]["concession_amount"] == 365 and out["l1"]["net_amount"] == 1135


def test_more_than_a_months_fee_is_refused_for_the_form_but_capped_at_admission(monkeypatch):
    rows = [_entry(1, 1500), _entry(2, 1500)]
    with pytest.raises(HTTPException) as e:
        _run(rows, 9999, monkeypatch=monkeypatch)
    assert e.value.status_code == 400
    _, out = _run(rows, 9999, strict=False, monkeypatch=monkeypatch)
    assert all(v["net_amount"] == 0 for v in out.values())


def test_month_discounted_to_zero_is_marked_waived_not_left_overdue(monkeypatch):
    rows = [_entry(1, 1500, status="overdue")]
    _, out = _run(rows, 1500, monkeypatch=monkeypatch)
    assert out["l1"]["net_amount"] == 0 and out["l1"]["status"] == "waived" and out["l1"]["concession_waived"] is True


def test_smaller_discount_restores_a_month_the_earlier_discount_waived(monkeypatch):
    rows = [_entry(1, 1500, status="waived", concession_waived=True, concession_amount=1500, concession_reason="old")]
    _, out = _run(rows, 100, monkeypatch=monkeypatch)
    assert out["l1"]["net_amount"] == 1400 and out["l1"]["status"] == "pending" and out["l1"]["concession_waived"] is False


def test_other_fee_heads_can_be_discounted_too_once_each(monkeypatch):
    rows = [{**_entry(1, 2500), "fee_component": "admission", "fee_type": "one_time", "month": ""},
            {**_entry(2, 500), "fee_component": "registration", "fee_type": "one_time", "month": ""},
            _entry(3, 1500), _entry(4, 1500)]
    monkeypatch.setattr(fees, "db", _Db(rows))
    monkeypatch.setattr(fees, "create_audit_log", _noop_audit)
    # the fake ledger returns every row for any query, so give each head only its own rows
    def _find(q, proj=None): return _Cursor([r for r in rows if r["fee_component"] == q["fee_component"]])
    fees.db.student_ledger.find = _find
    cat = {"name": "Merit", "category_id": "c1", "counts_as_sibling": False}
    asyncio.run(fees.apply_head_discounts("s1", {"admission": 1000, "tuition": 200}, "t", cat, {}))
    out = {op._filter["ledger_id"]: op._doc["$set"] for op in fees.db.student_ledger.ops}
    assert out["l1"]["net_amount"] == 1500 and "l2" not in out
    assert out["l3"]["net_amount"] == 1300 and out["l4"]["net_amount"] == 1300
    keys = fees.db.students.updates[0][1]["$set"]
    assert set(keys) == {"fee_discounts.admission", "fee_discounts.tuition"}
