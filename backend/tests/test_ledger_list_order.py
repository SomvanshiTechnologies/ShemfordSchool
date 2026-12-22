"""Fee list order: unpaid / overdue / partially paid first, fully paid last, each section by due date.

Display only: totals and the stored ledger must be identical to what they were before.
Runs the real /fees/ledger endpoint for every role against a throwaway database on the local Mongo.
"""
import asyncio
import os
import sys
import uuid

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_db")

from models import UserRole  # noqa: E402
from routes import fees  # noqa: E402


def e(ledger_id, status, due, comp="tuition", month=None, net=1000.0, paid=0.0, ftype="monthly"):
    rem = 0.0 if status == "paid" else round(net - paid, 2)
    return {"ledger_id": ledger_id, "student_id": "stu_1", "academic_year": "2026-2027", "fee_component": comp,
            "fee_type": ftype, "description": ledger_id, "month": month, "gross_amount": net, "net_amount": net,
            "concession_amount": 0.0, "late_fee_applied": 0, "due_date": due, "status": status,
            "amount_paid": paid if status != "paid" else net, "remaining_balance": rem}


def ids(entries):
    return [x["ledger_id"] for x in entries]


# ───────────────────────────── the ordering helper ─────────────────────────────

def test_unpaid_overdue_and_partially_paid_stay_in_the_top_section():
    out = fees.ledger_list_order([
        e("paid_early", "paid", "2026-04-10"),
        e("partial", "partially_paid", "2026-06-10", paid=400),
        e("overdue", "overdue", "2026-05-10"),
        e("pending", "pending", "2026-07-10"),
    ])
    assert ids(out) == ["overdue", "partial", "pending", "paid_early"]


def test_each_section_is_chronological_by_due_date():
    out = fees.ledger_list_order([
        e("paid_b", "paid", "2026-06-10"), e("unpaid_b", "pending", "2026-09-10"),
        e("paid_a", "paid", "2026-05-10"), e("unpaid_a", "overdue", "2026-07-10"),
    ])
    assert ids(out) == ["unpaid_a", "unpaid_b", "paid_a", "paid_b"]


def test_waived_entries_are_settled_and_go_to_the_bottom():
    assert ids(fees.ledger_list_order([e("w", "waived", "2026-04-10"), e("p", "pending", "2026-08-10")])) == ["p", "w"]


def test_same_day_fees_follow_the_fixed_fee_order():
    out = fees.ledger_list_order([
        e("exam", "pending", "2026-12-10", comp="exam_fee"), e("tuition", "pending", "2026-12-10", comp="tuition"),
        e("reg", "pending", "2026-12-10", comp="registration"), e("elearn", "pending", "2026-12-10", comp="e_learning"),
        e("adm", "pending", "2026-12-10", comp="admission"),
    ])
    assert ids(out) == ["reg", "adm", "exam", "tuition", "elearn"]


def test_ordering_returns_a_new_list_and_does_not_change_the_entries():
    entries = [e("p", "paid", "2026-04-10"), e("u", "pending", "2026-05-10")]
    before = [dict(x) for x in entries]
    out = fees.ledger_list_order(entries)
    assert entries == before and out is not entries and sum(x["net_amount"] for x in out) == 2000.0


def test_missing_due_dates_and_unknown_status_do_not_crash():
    out = fees.ledger_list_order([e("nodate", "pending", None), e("dated", "pending", "2026-05-10"), e("odd", "weird", "")])
    assert out[0]["ledger_id"] == "dated" and {x["ledger_id"] for x in out} == {"nodate", "dated", "odd"}


# ─────────────── the real endpoint, for every role (throwaway database) ───────────────

LEDGER = [
    e("paid_reg", "paid", "2026-12-10", comp="registration", ftype="one_time"),
    e("adm_partial", "partially_paid", "2026-12-10", comp="admission", ftype="one_time", net=2500, paid=650),
    e("caution", "overdue", "2026-12-10", comp="caution_deposit", ftype="one_time"),
    e("paid_tuition_dec", "paid", "2026-12-10", month="2026-12"),
    e("tuition_jan", "pending", "2027-01-10", month="2027-01"),
    e("tuition_feb_overdue", "overdue", "2026-11-10", month="2026-11"),
    e("paid_tuition_nov", "paid", "2026-11-10", month="2026-11"),
]
EXPECTED = {
    "one_time": ["adm_partial", "caution", "paid_reg"],
    "yearly": [],
    "monthly": ["tuition_feb_overdue", "tuition_jan", "paid_tuition_nov", "paid_tuition_dec"],
}


def _run_endpoint(monkeypatch, user):
    async def scenario():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=2000)
        name = f"ledger_order_test_{uuid.uuid4().hex[:8]}"
        tdb = client[name]
        try:
            await tdb.students.insert_one({"student_id": "stu_1", "user_id": "usr_stu", "parent_email": "parent@test.local",
                                           "first_name": "A", "last_name": "B", "class_name": "5th", "section": "Blue",
                                           "academic_year": "2026-2027", "is_active": True})
            # insert in a deliberately jumbled order
            await tdb.student_ledger.insert_many([dict(x) for x in reversed(LEDGER)])
            monkeypatch.setattr(fees, "db", tdb)

            async def current(request):
                return user

            async def no_scope(*a, **k):
                return None

            async def no_refresh(student_id):
                return None

            monkeypatch.setattr(fees, "get_current_user", current)
            monkeypatch.setattr(fees, "enforce_session_scope", no_scope)
            monkeypatch.setattr(fees, "refresh_overdue_for_student", no_refresh)
            before = await tdb.student_ledger.find({}, {"_id": 0}).to_list(100)
            result = await fees.get_student_ledger("stu_1", object())
            after = await tdb.student_ledger.find({}, {"_id": 0}).to_list(100)
            return result, before, after
        finally:
            await client.drop_database(name)
            client.close()

    return asyncio.run(scenario())


@pytest.mark.parametrize("role,extra", [
    (UserRole.ADMIN, {}), (UserRole.ACCOUNTANT, {}),
    (UserRole.STUDENT, {"user_id": "usr_stu"}),
    (UserRole.PARENT, {"email": "parent@test.local", "user_id": "usr_parent"}),
])
def test_endpoint_returns_unpaid_first_then_paid_for_every_role(monkeypatch, role, extra):
    user = {"user_id": "usr_x", "email": "x@test.local", "role": role, **extra}
    result, before, after = _run_endpoint(monkeypatch, user)
    got = {k: ids(v) for k, v in result["ledger"].items()}
    assert got == EXPECTED, role
    assert before == after                                              # nothing in the database was changed by reading


def test_endpoint_totals_and_payments_are_unchanged_by_the_ordering(monkeypatch):
    user = {"user_id": "usr_a", "email": "a@test.local", "role": UserRole.ADMIN}
    result, _, _ = _run_endpoint(monkeypatch, user)
    s = result["summary"]
    # pending/overdue count only what is still owed: adm 1,850 + caution 1,000 + jan 1,000 + overdue nov 1,000
    assert s["total_pending"] == 4850.0 and s["total_overdue"] == 2000.0
    assert s["months_paid"] == 2 and s["months_pending"] == 2      # tuition only: Jan (pending) + Nov (overdue)
    assert s["total_gross"] == sum(x["gross_amount"] for x in LEDGER)


def test_a_fee_that_becomes_paid_moves_to_the_bottom_on_the_next_load():
    before = [e("a", "pending", "2026-05-10"), e("b", "overdue", "2026-06-10"), e("c", "pending", "2026-07-10")]
    assert ids(fees.ledger_list_order(before)) == ["a", "b", "c"]
    after = [dict(x, status="paid") if x["ledger_id"] == "a" else x for x in before]      # fee "a" is now fully paid
    assert ids(fees.ledger_list_order(after)) == ["b", "c", "a"]


def test_a_partial_payment_keeps_the_fee_in_the_unpaid_section_until_it_is_fully_paid():
    pending = [e("a", "pending", "2026-05-10", net=1000), e("b", "pending", "2026-06-10")]
    partly = [dict(pending[0], status="partially_paid", amount_paid=400, remaining_balance=600), pending[1]]
    assert ids(fees.ledger_list_order(partly)) == ["a", "b"]                      # still on top
    full = [dict(pending[0], status="paid", amount_paid=1000, remaining_balance=0), pending[1]]
    assert ids(fees.ledger_list_order(full)) == ["b", "a"]
