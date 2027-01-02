"""A failed admission payment must be visible, retryable and safe.

Regression: a school typed a reference that was already on another student's payment. The server correctly refused it, but the admission
screen still said "Admission Successful", so the student was left with every fee unpaid (Overdue) and nobody knew. These tests cover:
  - the refusal is remembered on the admission (Payment Failed + the reason) and writes no payment
  - the duplicate message names who owns the reference; the duplicate check is never bypassed
  - Retry Payment collects only the admission fees still owing - never other months' tuition or another session's fees
  - partial payments, and a retry after one, allocate once and add up
  - a repeated / concurrent request can not take the same fee twice
  - the Unpaid Admission Payments report tells Payment Failed / Payment Pending / Part Paid apart
  - admissions and payments made before this existed are left as they were
Uses a throwaway database on the local Mongo.
"""
import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_db")

from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402

from models import UserRole  # noqa: E402
from routes import fees, fees_reports_extra as reports  # noqa: E402

YEAR = "2026-2027"
CFG = {"class_name": "5th", "registration_fee": 500, "admission_fee": 2500, "caution_deposit": 1000, "annual_charge": 4000,
       "monthly_tuition": 1350, "e_learning_fee": 150, "due_day": 10}
ADMISSION_TOTAL = 500 + 2500 + 1000 + 4000 + 1350 + 150      # one-time + yearly + first month


class FakeRequest:
    def __init__(self, body=None):
        self._body = body or {}

    async def json(self):
        return self._body


def scenario(monkeypatch, body):
    """Runs `body(tdb, today)` against a fresh database holding one admitted student (stu_1) with an onboarding record."""
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=2000)
        name = f"adm_fail_test_{uuid.uuid4().hex[:8]}"
        tdb = client[name]
        try:
            monkeypatch.setattr(fees, "db", tdb)
            monkeypatch.setattr(fees, "require_roles", lambda *a: (lambda request: _user()))
            await tdb.fee_payments.create_index([("transaction_id", 1)], unique=True, partialFilterExpression={"transaction_id": {"$type": "string"}})
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            await add_student(tdb, "stu_1", "A1", today)
            return await body(tdb, today)
        finally:
            await client.drop_database(name)
            client.close()
    return asyncio.run(go())


async def _user():
    return {"user_id": "usr_x", "role": UserRole.ADMIN, "email": "a@test.local", "name": "Admin"}


async def add_student(tdb, sid, adm_no, today, status="pending", onboarding=True):
    student = {"student_id": sid, "admission_number": adm_no, "first_name": f"N{adm_no}", "last_name": "Test", "class_name": "5th",
               "section": "Blue", "academic_year": YEAR, "admission_date": today, "is_active": True, "is_sibling": False, "parent_phone": "9000000000"}
    await tdb.students.insert_one(dict(student))
    await fees.create_admission_ledger(student, CFG, YEAR, today[:7])
    if onboarding:
        doc = {"onboarding_id": f"onb_{sid}", "student_id": sid, "status": "completed", "admission_fee_paid": False, "created_by": "usr_x"}
        if status:
            doc["admission_payment_status"] = status
        await tdb.onboarding.insert_one(doc)


async def pay(body):
    return await fees.record_admission_payment(FakeRequest(body))


async def onb(tdb, sid="stu_1"):
    return await tdb.onboarding.find_one({"student_id": sid}, {"_id": 0})


def refused(coro_result_or_exc):
    return isinstance(coro_result_or_exc, HTTPException)


async def try_pay(body):
    try:
        return await pay(body)
    except HTTPException as e:
        return e


# ───────────────────────── failure is remembered, nothing is written ─────────────────────────

def test_a_refused_payment_is_remembered_as_failed_and_writes_no_payment(monkeypatch):
    async def body(tdb, today):
        first = await pay({"student_id": "stu_1", "payment_method": "online", "transaction_id": "59723"})
        assert first["amount"] == ADMISSION_TOTAL
        await add_student(tdb, "stu_2", "A2", today)
        before = await tdb.student_ledger.find({"student_id": "stu_2"}, {"_id": 0}).to_list(100)
        err = await try_pay({"student_id": "stu_2", "payment_method": "online", "transaction_id": "59723"})
        assert refused(err) and err.status_code == 409
        # the message names the receipt and student that hold the reference
        assert first["receipt_number"] in err.detail and "NA1" in err.detail and "59723" in err.detail
        assert await tdb.fee_payments.count_documents({"student_id": "stu_2"}) == 0
        assert await tdb.fee_payments.count_documents({}) == 1                      # the original payment is untouched
        assert await tdb.student_ledger.find({"student_id": "stu_2"}, {"_id": 0}).to_list(100) == before     # fees unchanged
        o = await onb(tdb, "stu_2")
        assert o["admission_payment_status"] == "failed" and "59723" in o["admission_payment_error"] and o["admission_payment_attempts"] == 1
        assert o["admission_fee_paid"] is False
        assert (await onb(tdb, "stu_1"))["admission_payment_status"] == "paid"      # the other admission is not disturbed
    scenario(monkeypatch, body)


def test_the_duplicate_check_is_never_bypassed_by_a_retry(monkeypatch):
    async def body(tdb, today):
        await pay({"student_id": "stu_1", "payment_method": "online", "transaction_id": "R1"})
        await add_student(tdb, "stu_2", "A2", today)
        for _ in range(3):
            err = await try_pay({"student_id": "stu_2", "payment_method": "online", "transaction_id": "R1"})
            assert refused(err) and err.status_code == 409
        assert await tdb.fee_payments.count_documents({}) == 1
        assert (await onb(tdb, "stu_2"))["admission_payment_attempts"] == 3
    scenario(monkeypatch, body)


def test_check_transaction_reports_who_owns_a_reference(monkeypatch):
    async def body(tdb, today):
        rec = await pay({"student_id": "stu_1", "payment_method": "online", "transaction_id": "UTR-1"})
        hit = await fees.check_transaction(FakeRequest(), transaction_id="UTR-1")
        assert hit["exists"] and hit["receipt_number"] == rec["receipt_number"] and hit["admission_number"] == "A1"
        assert (await fees.check_transaction(FakeRequest(), transaction_id="UTR-2"))["exists"] is False
        assert (await fees.check_transaction(FakeRequest(), transaction_id="  "))["exists"] is False
    scenario(monkeypatch, body)


# ───────────────────────── retry ─────────────────────────

def test_retry_after_a_failure_collects_once_and_marks_everything_consistently(monkeypatch):
    async def body(tdb, today):
        await pay({"student_id": "stu_1", "payment_method": "online", "transaction_id": "59723"})
        await add_student(tdb, "stu_2", "A2", today)
        assert refused(await try_pay({"student_id": "stu_2", "payment_method": "online", "transaction_id": "59723"}))
        students_before, ledger_count = await tdb.students.count_documents({}), await tdb.student_ledger.count_documents({"student_id": "stu_2"})
        res = await pay({"student_id": "stu_2", "payment_method": "online", "transaction_id": "88001"})      # corrected reference
        assert res["amount"] == ADMISSION_TOTAL
        # nothing was recreated
        assert await tdb.students.count_documents({}) == students_before
        assert await tdb.student_ledger.count_documents({"student_id": "stu_2"}) == ledger_count
        pays = await tdb.fee_payments.find({"student_id": "stu_2"}, {"_id": 0}).to_list(10)
        assert len(pays) == 1 and pays[0]["transaction_id"] == "88001" and pays[0]["amount"] == ADMISSION_TOTAL
        paid = [e for e in await tdb.student_ledger.find({"student_id": "stu_2", "status": "paid"}, {"_id": 0}).to_list(100)]
        assert round(sum(e["amount_paid"] for e in paid), 2) == ADMISSION_TOTAL
        assert all(len(e["payment_allocations"]) == 1 and e["payment_allocations"][0]["payment_id"] == pays[0]["payment_id"] for e in paid)
        o = await onb(tdb, "stu_2")
        assert o["admission_payment_status"] == "paid" and o["admission_payment_error"] is None and o["admission_fee_paid"] is True
        assert o["admission_fee_receipt"] == pays[0]["receipt_number"]
        assert o["admission_payment_attempts"] == 2                                                  # the failed try + this one
    scenario(monkeypatch, body)


def test_retry_never_touches_other_months_or_other_sessions(monkeypatch):
    async def body(tdb, today):
        # an unrelated pending one-time fee from another session
        await tdb.student_ledger.insert_one({"ledger_id": "ldg_old", "student_id": "stu_1", "academic_year": "2025-2026", "fee_type": "one_time",
                                             "fee_component": "registration", "status": "overdue", "gross_amount": 300, "net_amount": 300,
                                             "concession_amount": 0, "amount_paid": 0, "remaining_balance": 300, "due_date": "2025-04-10"})
        res = await pay({"student_id": "stu_1", "payment_method": "cash"})
        assert res["amount"] == ADMISSION_TOTAL
        old = await tdb.student_ledger.find_one({"ledger_id": "ldg_old"}, {"_id": 0})
        assert old["status"] == "overdue" and old["amount_paid"] == 0 and not old.get("payment_allocations")
        later = await tdb.student_ledger.find({"student_id": "stu_1", "fee_type": "monthly", "month": {"$ne": today[:7]}}, {"_id": 0}).to_list(100)
        assert later and all(e["status"] in ("pending", "overdue") and not e.get("amount_paid") for e in later)
        # a retry when everything is already paid is refused and is not recorded as a failure
        err = await try_pay({"student_id": "stu_1", "payment_method": "cash"})
        assert refused(err) and err.status_code == 400 and "No pending admission fees" in err.detail
        assert await tdb.fee_payments.count_documents({"student_id": "stu_1"}) == 1
        assert (await onb(tdb))["admission_payment_status"] == "paid"
    scenario(monkeypatch, body)


# ───────────────────────── partial payments ─────────────────────────

def test_partial_then_retry_collects_exactly_the_rest_with_one_allocation_each(monkeypatch):
    async def body(tdb, today):
        p1 = await pay({"student_id": "stu_1", "payment_method": "cash", "amount": 3000})
        assert p1["is_partial"] and p1["balance_due"] == ADMISSION_TOTAL - 3000
        o = await onb(tdb)
        assert o["admission_payment_status"] == "partial" and o["admission_fee_paid"] is False
        p2 = await pay({"student_id": "stu_1", "payment_method": "cash"})             # the retry / second part: no amount = the rest
        assert p2["amount"] == ADMISSION_TOTAL - 3000 and not p2["is_partial"]
        pays = await tdb.fee_payments.find({"student_id": "stu_1"}, {"_id": 0}).to_list(10)
        assert round(sum(p["amount"] for p in pays), 2) == ADMISSION_TOTAL
        entries = await tdb.student_ledger.find({"student_id": "stu_1", "status": "paid"}, {"_id": 0}).to_list(100)
        assert round(sum(e["amount_paid"] for e in entries), 2) == ADMISSION_TOTAL
        for e in entries:
            assert e["remaining_balance"] == 0 and e["amount_paid"] == e["net_amount"]
            ids = [a["payment_id"] for a in e["payment_allocations"]]
            assert len(ids) == len(set(ids))                                          # one allocation per payment, never duplicated
            assert round(sum(a["amount"] for a in e["payment_allocations"]), 2) == e["amount_paid"]
        assert (await onb(tdb))["admission_payment_status"] == "paid"
    scenario(monkeypatch, body)


def test_asking_for_more_than_is_left_after_a_partial_is_refused(monkeypatch):
    async def body(tdb, today):
        await pay({"student_id": "stu_1", "payment_method": "cash", "amount": 3000})
        err = await try_pay({"student_id": "stu_1", "payment_method": "cash", "amount": ADMISSION_TOTAL})
        assert refused(err) and err.status_code == 400 and "exceeds" in err.detail
        assert await tdb.fee_payments.count_documents({}) == 1
    scenario(monkeypatch, body)


# ───────────────────────── repeated / concurrent requests ─────────────────────────

def test_two_identical_requests_at_once_take_the_fees_only_once(monkeypatch):
    async def body(tdb, today):
        results = await asyncio.gather(*[try_pay({"student_id": "stu_1", "payment_method": "cash"}) for _ in range(4)])
        ok = [r for r in results if not isinstance(r, HTTPException)]
        assert len(ok) == 1, [getattr(r, "detail", "ok") for r in results]
        assert all(r.status_code in (400, 409) for r in results if isinstance(r, HTTPException))
        assert await tdb.fee_payments.count_documents({"student_id": "stu_1"}) == 1
        entries = await tdb.student_ledger.find({"student_id": "stu_1", "status": "paid"}, {"_id": 0}).to_list(100)
        assert round(sum(e["amount_paid"] for e in entries), 2) == ADMISSION_TOTAL
        assert all(len(e["payment_allocations"]) == 1 for e in entries)
    scenario(monkeypatch, body)


def test_a_retry_after_a_lost_response_does_not_charge_again(monkeypatch):
    async def body(tdb, today):
        await pay({"student_id": "stu_1", "payment_method": "online", "transaction_id": "LOST-1"})    # saved; the answer never reached the screen
        err = await try_pay({"student_id": "stu_1", "payment_method": "online", "transaction_id": "LOST-1"})
        assert refused(err) and err.status_code == 400 and "No pending admission fees" in err.detail   # told "already paid"
        assert await tdb.fee_payments.count_documents({}) == 1
    scenario(monkeypatch, body)


# ───────────────────────── Unpaid Admission Payments report ─────────────────────────

def test_report_tells_failed_pending_and_part_paid_apart_and_leaves_paid_out(monkeypatch):
    async def body(tdb, today):
        await add_student(tdb, "stu_fail", "F1", today)
        await add_student(tdb, "stu_pend", "P1", today)
        await add_student(tdb, "stu_part", "Q1", today)
        await add_student(tdb, "stu_old", "O1", today, status=None)               # an admission from before the status existed
        await pay({"student_id": "stu_1", "payment_method": "online", "transaction_id": "T-PAID"})    # fully paid -> not listed
        await pay({"student_id": "stu_part", "payment_method": "cash", "amount": 3000})
        assert refused(await try_pay({"student_id": "stu_fail", "payment_method": "online", "transaction_id": "T-PAID"}))
        rows = {r["admission_number"]: r for r in await reports._unpaid_admission_rows(student_status="active")}
        assert set(rows) == {"F1", "P1", "Q1", "O1"}
        assert rows["F1"]["payment_status"] == "Payment Failed" and "T-PAID" in rows["F1"]["reason"] and rows["F1"]["attempts"] == "1"
        assert rows["P1"]["payment_status"] == "Payment Pending" and rows["P1"]["reason"] == ""
        assert rows["Q1"]["payment_status"] == "Part Paid"
        assert rows["O1"]["payment_status"] == "Payment Pending"
        # outstanding is what the ledger says is owing (admission-time fees only), so it agrees with the Fees page
        assert rows["P1"]["outstanding"] == 500 + 2500 + 1000 + 4000
        owing_q = sum(e["net_amount"] - e["amount_paid"] for e in await tdb.student_ledger.find(
            {"student_id": "stu_part", "fee_type": {"$in": ["one_time", "yearly"]}, "status": {"$in": ["pending", "overdue"]}}, {"_id": 0}).to_list(100))
        assert rows["Q1"]["outstanding"] == owing_q and 0 < owing_q < 8000
        # the screen always sends a session: the filter, and the date / phone columns, must work with it
        in_year = {r["admission_number"]: r for r in await reports._unpaid_admission_rows(academic_year=YEAR, student_status="active")}
        assert set(in_year) == {"F1", "P1", "Q1", "O1"}
        assert in_year["F1"]["admission_date"] == today and in_year["F1"]["mobile"] == "9000000000"
        assert await reports._unpaid_admission_rows(academic_year="2099-2100", student_status="active") == []
        assert {r["admission_number"] for r in await reports._unpaid_admission_rows(duration="today", student_status="active")} == {"F1", "P1", "Q1", "O1"}
        # once the failed one is paid the report drops it
        await pay({"student_id": "stu_fail", "payment_method": "online", "transaction_id": "T-NEW"})
        assert "F1" not in {r["admission_number"] for r in await reports._unpaid_admission_rows(student_status="active")}
    scenario(monkeypatch, body)


def test_a_payment_made_from_the_fees_page_clears_the_admission_status(monkeypatch):
    async def body(tdb, today):
        await tdb.onboarding.update_one({"student_id": "stu_1"}, {"$set": {"admission_payment_status": "failed", "admission_payment_error": "x"}})
        await tdb.student_ledger.update_many({"student_id": "stu_1", "fee_type": {"$in": ["one_time", "yearly"]}},
                                             {"$set": {"status": "paid", "amount_paid": 1, "remaining_balance": 0}})
        await fees._sync_admission_payment_status("stu_1")
        o = await onb(tdb)
        assert o["admission_payment_status"] == "paid" and o["admission_payment_error"] is None
    scenario(monkeypatch, body)


# ───────────────────────── existing records are unaffected ─────────────────────────

def test_admissions_and_payments_from_before_are_left_exactly_as_they_were(monkeypatch):
    async def body(tdb, today):
        await add_student(tdb, "stu_old", "O1", today, status=None)
        old_pay = {"payment_id": "pay_old", "student_id": "stu_old", "amount": 100, "payment_method": "cash", "receipt_number": "REC/OLD/1",
                   "transaction_id": None, "collected_by": "usr_x", "academic_year": YEAR, "payment_date": today}
        await tdb.fee_payments.insert_one(dict(old_pay))
        before_onb, before_pay = await onb(tdb, "stu_old"), await tdb.fee_payments.find_one({"payment_id": "pay_old"}, {"_id": 0})
        before_ledger = await tdb.student_ledger.find({"student_id": "stu_old"}, {"_id": 0}).to_list(100)
        # activity on another student, a failure on another student, a status sync on the old one, and the report
        await pay({"student_id": "stu_1", "payment_method": "online", "transaction_id": "X1"})
        await add_student(tdb, "stu_2", "A2", today)
        await try_pay({"student_id": "stu_2", "payment_method": "online", "transaction_id": "X1"})
        await fees._sync_admission_payment_status("stu_old")
        await reports._unpaid_admission_rows(student_status="active")
        assert await onb(tdb, "stu_old") == before_onb and "admission_payment_status" not in before_onb
        assert await tdb.fee_payments.find_one({"payment_id": "pay_old"}, {"_id": 0}) == before_pay
        assert await tdb.student_ledger.find({"student_id": "stu_old"}, {"_id": 0}).to_list(100) == before_ledger
    scenario(monkeypatch, body)


# ───────────────────────── Fees Collection Report: Collect By ─────────────────────────

def test_fees_collection_report_filters_by_the_user_who_collected_the_payment(monkeypatch):
    async def body(tdb, today):
        await tdb.users.insert_many([{"user_id": "usr_x", "name": "Main Admin", "email": "a@test.local", "role": "admin"},
                                     {"user_id": "usr_acc", "name": "Asha Accountant", "email": "asha@test.local", "role": "accountant"}])
        await pay({"student_id": "stu_1", "payment_method": "online", "transaction_id": "T-ADMIN"})             # collected by usr_x (admin)
        await add_student(tdb, "stu_2", "A2", today)                                                              # same class, created by usr_x
        acc = {"user_id": "usr_acc", "role": UserRole.ACCOUNTANT, "email": "asha@test.local", "name": "Asha Accountant"}

        async def _acc():
            return acc
        monkeypatch.setattr(fees, "require_roles", lambda *a: (lambda request: _acc()))
        await pay({"student_id": "stu_2", "payment_method": "cash"})                                              # collected by usr_acc
        numbers = lambda rows: {r["admission_number"] for r in rows}
        assert numbers(await fees._collect_report_rows()) == {"A1", "A2"}                                        # everyone
        only_acc = await fees._collect_report_rows(collected_by="usr_acc")
        assert numbers(only_acc) == {"A2"} and {r["collected_by"] for r in only_acc} == {"Asha Accountant"}
        assert round(sum(r["total_collected"] for r in only_acc), 2) == ADMISSION_TOTAL
        assert all(r["receipt_numbers"] and r["payment_modes"] == "Cash" and r["transaction_ids"] == "" for r in only_acc)
        only_admin = await fees._collect_report_rows(collected_by="usr_x")
        assert numbers(only_admin) == {"A1"} and {r["transaction_ids"] for r in only_admin} == {"T-ADMIN"}
        assert {r["payment_modes"] for r in only_admin} == {"Online"}
        assert numbers(await fees._collect_report_rows(collected_by="usr_x,usr_acc")) == {"A1", "A2"}            # a whole role
        assert await fees._collect_report_rows(collected_by="none") == []                                        # a role nobody is in
        # with a date filter: today's collections by the accountant, and none on a past day
        assert numbers(await fees._collect_report_rows(collected_by="usr_acc", duration="today")) == {"A2"}
        assert await fees._collect_report_rows(collected_by="usr_acc", duration="custom", start_date="2020-01-01", end_date="2020-01-31") == []
        # the filter follows who took the payment, not who created the student
        assert (await tdb.students.find_one({"student_id": "stu_2"}))["student_id"] == "stu_2"
        assert (await tdb.fee_payments.find_one({"student_id": "stu_2"}, {"_id": 0}))["collected_by"] == "usr_acc"
    scenario(monkeypatch, body)
