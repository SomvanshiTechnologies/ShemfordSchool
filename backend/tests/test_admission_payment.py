"""The admission payment must collect exactly what the admission fee breakdown ("Total due at admission") shows.

Regression: the breakdown included the first month's E-Learning fee, but the payment only collected the first
month's tuition, so E-Learning was left unpaid (and went overdue). Uses a throwaway database on the local Mongo.
"""
import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_db")

from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402

from models import UserRole  # noqa: E402
from routes import fees  # noqa: E402

YEAR = "2026-2027"
CFG = {"class_name": "5th", "registration_fee": 500, "admission_fee": 2500, "caution_deposit": 1000, "annual_charge": 4000,
       "monthly_tuition": 1350, "e_learning_fee": 150, "due_day": 10}


class FakeRequest:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def run_admission_payment(monkeypatch, cfg, body_extra=None):
    async def scenario():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=2000)
        name = f"adm_pay_test_{uuid.uuid4().hex[:8]}"
        tdb = client[name]
        try:
            monkeypatch.setattr(fees, "db", tdb)
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            student = {"student_id": "stu_1", "admission_number": "A1", "first_name": "A", "last_name": "B", "class_name": "5th",
                       "section": "Blue", "academic_year": YEAR, "admission_date": today, "is_active": True, "is_sibling": False}
            await tdb.students.insert_one(dict(student))
            await fees.create_admission_ledger(student, cfg, YEAR, today[:7])

            async def user_dep(*allowed):
                return {"user_id": "usr_x", "role": UserRole.ADMIN, "email": "a@test.local", "name": "Admin"}

            def factory(*allowed):
                async def dep(request):
                    return {"user_id": "usr_x", "role": UserRole.ADMIN, "email": "a@test.local", "name": "Admin"}
                return dep

            monkeypatch.setattr(fees, "require_roles", factory)
            res = await fees.record_admission_payment(FakeRequest({"student_id": "stu_1", "payment_method": "cash", **(body_extra or {})}))
            entries = await tdb.student_ledger.find({"student_id": "stu_1"}, {"_id": 0}).to_list(100)
            payments = await tdb.fee_payments.find({"student_id": "stu_1"}, {"_id": 0}).to_list(10)
            return res, entries, payments, today[:7]
        finally:
            await client.drop_database(name)
            client.close()

    return asyncio.run(scenario())


def test_admission_payment_collects_exactly_the_total_due_at_admission(monkeypatch):
    _, entries, payments, month = run_admission_payment(monkeypatch, CFG)
    shown = sum(i["net_amount"] for i in fees.build_admission_fee_breakdown(CFG, False))       # what the screen says is due
    assert shown == 500 + 2500 + 1000 + 4000 + 1350 + 150
    assert len(payments) == 1 and payments[0]["amount"] == shown
    first = {e["fee_component"]: e for e in entries if e.get("month") == month}
    assert first["tuition"]["status"] == "paid" and first["e_learning"]["status"] == "paid"      # the bug left E-Learning unpaid
    # later months are untouched
    later = [e for e in entries if e.get("month") and e["month"] != month]
    assert later and all(e["status"] == "pending" for e in later)


def test_admission_payment_without_e_learning_is_unchanged(monkeypatch):
    cfg = {**CFG, "e_learning_fee": 0}
    _, entries, payments, month = run_admission_payment(monkeypatch, cfg)
    assert payments[0]["amount"] == 500 + 2500 + 1000 + 4000 + 1350
    assert not any(e["fee_component"] == "e_learning" for e in entries)


def test_partial_admission_payment_still_fills_oldest_first_and_stops_at_the_amount(monkeypatch):
    _, entries, payments, _ = run_admission_payment(monkeypatch, CFG, {"amount": 2500})
    assert payments[0]["amount"] == 2500
    assert round(sum(e["amount_paid"] for e in entries), 2) == 2500
