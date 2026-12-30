"""Accountant role rules.

Accountant may: view/edit student details, run admissions, run upgradations, collect fees.
Accountant may also: back-date a fee payment and change an admission number.
Discounts (concession, sibling flag, sibling discount amounts) only when an admin has switched "can give discounts" on for that
account (off by default). Accountant may NOT: set the daily fine, or change a student's access/status fields.
Admins keep every ability.

The handlers are called directly with a stand-in for require_roles that enforces the same role list the real
dependency would, so no server, token or database is needed.
"""
import inspect
import os
import re
import sys
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_db")

from models import UserRole  # noqa: E402
from routes import fees, onboarding, students, upgradation  # noqa: E402


class FakeRequest:
    def __init__(self, body=None):
        self._body = body or {}
        self.headers, self.cookies, self.query_params = {}, {}, {}

    async def json(self):
        return self._body


def as_role(monkeypatch, module, role, discount=False):
    """Make require_roles / get_current_user in `module` behave as a logged-in user with `role`.
    `discount` is the admin-controlled "can give discounts" switch of an accountant account."""
    user = {"user_id": f"u_{role}", "role": role, "email": f"{role}@test.local", "name": role,
            "can_apply_discount": discount}

    def factory(*allowed):
        async def dep(request):
            if role not in allowed:
                raise HTTPException(status_code=403, detail="Access denied")
            return user
        return dep

    async def current(request):
        return user

    monkeypatch.setattr(module, "require_roles", factory)
    if hasattr(module, "require_discount_access"):
        async def discount_dep(request):
            u = await factory(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
            if not module.can_give_discount(u):
                raise HTTPException(status_code=403, detail="Giving discounts is switched off for your account.")
            return u
        monkeypatch.setattr(module, "require_discount_access", discount_dep)
    if hasattr(module, "get_current_user"):
        monkeypatch.setattr(module, "get_current_user", current)


class _Coll:
    def __init__(self, doc=None):
        self.doc = doc
        self.updates = []

    async def find_one(self, *a, **k):
        return dict(self.doc) if self.doc else None

    async def update_one(self, flt, upd, **k):
        self.updates.append(upd)

    async def count_documents(self, *a, **k):
        return 0


class _Db:
    def __init__(self, student=None):
        self.students = _Coll(student)
        self.class_structures = _Coll({"name": "5th", "sections": [{"section_name": "Blue", "capacity": 40}]})


def role_args(handler):
    """The roles passed to require_roles(...) inside a handler's source."""
    m = re.search(r"require_roles\(([^)]*)\)", inspect.getsource(handler))
    return {a.strip().replace("UserRole.", "") for a in m.group(1).split(",")}


# ───────────────────────────────── role lists ─────────────────────────────────

@pytest.mark.parametrize("handler", [
    students.update_student,                       # edit student details
    onboarding.start_onboarding, onboarding.complete_onboarding,
    onboarding.list_onboarding_applications, onboarding.get_onboarding_application,
    onboarding.list_draft_onboarding_applications, onboarding.get_required_documents,   # admission screens
    upgradation.request_upgrade, upgradation.create_upgrade_fee_entry,                  # upgradation
])
def test_accountant_has_the_permissions_they_need(handler):
    assert "ACCOUNTANT" in role_args(handler) and "ADMIN" in role_args(handler)


def test_discount_dependency_is_admin_or_accountant_with_the_switch_on():
    import auth_utils
    on = {"role": "accountant", "can_apply_discount": True}
    off = {"role": "accountant", "can_apply_discount": False}
    assert auth_utils.can_give_discount({"role": "admin"})
    assert auth_utils.can_give_discount(on) and not auth_utils.can_give_discount(off)
    assert not auth_utils.can_give_discount({"role": "accountant"})                # no switch stored = off
    assert not auth_utils.can_give_discount({"role": "teacher", "can_apply_discount": True})


def test_upgradation_approval_stays_with_admin():
    for h in (upgradation.approve_upgrade, upgradation.reject_upgrade):
        assert role_args(h) == {"ADMIN"}


# ───────────────────────────────── no discounts ─────────────────────────────────

@pytest.mark.anyio
async def test_concession_needs_admin_or_an_accountant_with_the_discount_switch_on(monkeypatch):
    monkeypatch.setattr(fees, "db", _Db(student=None))
    body = {"student_id": "stu_1", "concession_amount": 100}
    as_role(monkeypatch, fees, UserRole.ACCOUNTANT, discount=False)
    with pytest.raises(HTTPException) as e:
        await fees.apply_concession(FakeRequest(body))
    assert e.value.status_code == 403
    for role, switch in ((UserRole.ACCOUNTANT, True), (UserRole.ADMIN, False)):
        as_role(monkeypatch, fees, role, discount=switch)
        with pytest.raises(HTTPException) as e:
            await fees.apply_concession(FakeRequest(body))
        # got past the permission check: a concession also needs a discount category, so the caller is asked for one
        assert e.value.status_code == 400 and "category" in e.value.detail.lower(), role


def _not_refused_for_discount(exc):
    return not (exc.status_code == 403 and "discount" in exc.detail.lower())


@pytest.mark.anyio
async def test_sibling_discount_amounts_in_fee_config_follow_the_accountants_discount_switch(monkeypatch):
    for switch in (False, True):
        as_role(monkeypatch, fees, UserRole.ACCOUNTANT, discount=switch)
        for field in ("sibling_admission_discount_amount", "sibling_tuition_discount_amount"):
            try:
                await fees.create_fee_component_config(FakeRequest({"class_name": "5th", field: 500}))
                refused = False
            except HTTPException as exc:
                refused = not _not_refused_for_discount(exc)
            except Exception:
                refused = False                              # later steps need the full database
            assert refused == (not switch), (switch, field)


@pytest.mark.anyio
async def test_changing_an_existing_sibling_discount_follows_the_switch_and_the_fine_stays_admin_only(monkeypatch):
    class Cfg(_Coll):
        async def find_one(self, *a, **k):
            return {"config_id": "c1", "class_name": "5th", "academic_year": "2026-2027",
                    "sibling_admission_discount_amount": 1000, "sibling_tuition_discount_amount": 300}

    db = _Db()
    db.fee_component_configs = Cfg()
    monkeypatch.setattr(fees, "db", db)
    as_role(monkeypatch, fees, UserRole.ACCOUNTANT, discount=False)
    with pytest.raises(HTTPException) as e:
        await fees.update_fee_component_config("c1", FakeRequest({"sibling_tuition_discount_amount": 999}))
    assert e.value.status_code == 403
    # echoing the unchanged value while editing a fee is not a discount change
    try:
        await fees.update_fee_component_config("c1", FakeRequest(
            {"monthly_tuition": 1200, "sibling_tuition_discount_amount": 300, "sibling_admission_discount_amount": 1000}))
    except HTTPException as exc:
        assert exc.status_code != 403, exc.detail
    except Exception:
        pass
    as_role(monkeypatch, fees, UserRole.ACCOUNTANT, discount=True)
    try:
        await fees.update_fee_component_config("c1", FakeRequest({"sibling_tuition_discount_amount": 999}))
    except HTTPException as exc:
        assert _not_refused_for_discount(exc), exc.detail
    except Exception:
        pass
    with pytest.raises(HTTPException) as e:                  # the daily fine stays admin-only whatever the switch
        await fees.update_fee_component_config("c1", FakeRequest({"late_fee": 50}))
    assert e.value.status_code == 403


@pytest.mark.anyio
async def test_sibling_flag_in_admission_follows_the_accountants_discount_switch(monkeypatch):
    as_role(monkeypatch, onboarding, UserRole.ACCOUNTANT, discount=False)
    for body in ({"is_sibling": True}, {"sibling_student_id": "stu_9"}):
        with pytest.raises(HTTPException) as e:
            await onboarding.start_onboarding(FakeRequest(body))
        assert e.value.status_code == 403 and "discount" in e.value.detail.lower()
    as_role(monkeypatch, onboarding, UserRole.ACCOUNTANT, discount=True)
    for body in ({"is_sibling": True}, {"sibling_student_id": "stu_9"}):
        try:
            await onboarding.start_onboarding(FakeRequest(body))
        except HTTPException as exc:
            assert _not_refused_for_discount(exc), exc.detail
        except Exception:
            pass


@pytest.mark.anyio
async def test_sibling_flag_on_a_student_follows_the_switch_and_access_fields_stay_admin_only(monkeypatch):
    old = {"student_id": "stu_1", "class_name": "5th", "section": "Blue", "academic_year": "2026-2027",
           "is_active": True, "is_sibling": False, "first_name": "Aarav"}

    async def writable(year):
        return None

    monkeypatch.setattr("routes.fees.ensure_session_writable", writable)
    # switch off: the sibling flag is refused, as are access/status fields
    monkeypatch.setattr(students, "db", _Db(old))
    as_role(monkeypatch, students, UserRole.ACCOUNTANT, discount=False)
    for field, value in (("is_sibling", True), ("is_active", False), ("fee_status", "paid"), ("user_id", "x")):
        with pytest.raises(HTTPException) as e:
            await students.update_student("stu_1", FakeRequest({field: value}))
        assert e.value.status_code == 403, field
    # switch on: the sibling flag goes through, access/status fields are still refused
    db = _Db(old)
    monkeypatch.setattr(students, "db", db)
    as_role(monkeypatch, students, UserRole.ACCOUNTANT, discount=True)
    await students.update_student("stu_1", FakeRequest({"first_name": "Aarav K", "is_sibling": True}))
    assert db.students.updates[0]["$set"]["is_sibling"] is True
    with pytest.raises(HTTPException) as e:
        await students.update_student("stu_1", FakeRequest({"is_active": False}))
    assert e.value.status_code == 403


@pytest.mark.anyio
async def test_admin_may_still_set_the_sibling_flag_when_editing_a_student(monkeypatch):
    old = {"student_id": "stu_1", "class_name": "5th", "section": "Blue", "academic_year": "2026-2027",
           "is_active": True, "is_sibling": False}

    async def writable(year):
        return None

    db = _Db(old)
    monkeypatch.setattr(students, "db", db)
    monkeypatch.setattr("routes.fees.ensure_session_writable", writable)
    as_role(monkeypatch, students, UserRole.ADMIN)
    await students.update_student("stu_1", FakeRequest({"is_sibling": True}))
    assert db.students.updates[0]["$set"] == {"is_sibling": True}


# ───────────────────────────────── upgradation ─────────────────────────────────

@pytest.mark.anyio
async def test_accountant_cannot_force_an_upgrade_or_override_capacity(monkeypatch):
    as_role(monkeypatch, upgradation, UserRole.ACCOUNTANT)
    for flag in ("force_upgrade", "admin_override"):
        with pytest.raises(HTTPException) as e:
            await upgradation.request_upgrade("stu_1", FakeRequest({"to_class": "6th", "to_section": "Blue", flag: True}))
        assert e.value.status_code == 403


@pytest.mark.anyio
async def test_accountant_can_start_an_upgrade(monkeypatch):
    monkeypatch.setattr(upgradation, "db", _Db({"student_id": "stu_1", "class_name": "5th"}))
    as_role(monkeypatch, upgradation, UserRole.ACCOUNTANT)
    with pytest.raises(HTTPException) as e:        # no to_class: passes the role gate, fails validation
        await upgradation.request_upgrade("stu_1", FakeRequest({}))
    assert e.value.status_code == 400 and "to_class" in e.value.detail


# ───────────────────────────────── no back-dating ─────────────────────────────────

class _Stop(Exception):
    pass


def _today():
    return datetime.now().strftime("%Y-%m-%d")


@pytest.mark.anyio
async def test_accountant_can_back_date_a_fee_payment(monkeypatch):
    monkeypatch.setattr(fees, "db", _Db({"student_id": "stu_1"}))

    async def stop(*a, **k):
        raise _Stop()

    monkeypatch.setattr(fees, "refresh_overdue_for_student", stop)     # first step after the date rule
    as_role(monkeypatch, fees, UserRole.ACCOUNTANT)
    old = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")
    for body in ({"student_id": "stu_1", "payment_date": old}, {"student_id": "stu_1", "payment_date": _today()},
                 {"student_id": "stu_1"}):
        with pytest.raises(_Stop):                  # not refused: reaches the payment logic
            await fees.pay_fee(FakeRequest(body))


@pytest.mark.anyio
async def test_admin_can_still_back_date(monkeypatch):
    monkeypatch.setattr(fees, "db", _Db({"student_id": "stu_1"}))

    async def stop(*a, **k):
        raise _Stop()

    monkeypatch.setattr(fees, "refresh_overdue_for_student", stop)
    as_role(monkeypatch, fees, UserRole.ADMIN)
    old = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
    with pytest.raises(_Stop):                      # not refused: reaches the payment logic
        await fees.pay_fee(FakeRequest({"student_id": "stu_1", "payment_date": old}))


@pytest.mark.anyio
async def test_accountant_and_admin_can_change_an_admission_number_but_it_must_be_unique(monkeypatch):
    old = {"student_id": "stu_1", "class_name": "5th", "section": "Blue", "academic_year": "2026-2027",
           "is_active": True, "admission_number": "260101"}

    async def writable(year):
        return None

    monkeypatch.setattr("routes.fees.ensure_session_writable", writable)
    for role in (UserRole.ACCOUNTANT, UserRole.ADMIN):
        db = _Db(old)

        class _NoClash(type(db.students)):
            async def find_one(self, flt, *a, **k):          # the "is this number taken?" lookup finds nobody
                return None if "admission_number" in flt else await super().find_one(flt, *a, **k)

        class _Many:
            async def update_many(self, *a, **k):
                return None

        db.students = _NoClash(old)
        db.student_ledger = db.fee_payments = _Many()
        monkeypatch.setattr(students, "db", db)
        as_role(monkeypatch, students, role)
        await students.update_student("stu_1", FakeRequest({"admission_number": "260150"}))
        assert db.students.updates[0]["$set"]["admission_number"] == "260150", role

    # a number already used by another student is refused
    db = _Db(old)
    monkeypatch.setattr(students, "db", db)               # this stand-in finds a student for every lookup
    as_role(monkeypatch, students, UserRole.ACCOUNTANT)
    with pytest.raises(HTTPException) as e:
        await students.update_student("stu_1", FakeRequest({"admission_number": "260150"}))
    assert e.value.status_code == 409


# ───────────────────────────── reversing a payment: admin only ─────────────────────────────

def test_only_an_admin_can_reverse_a_payment():
    assert role_args(fees.reverse_payment) == {"ADMIN"}


@pytest.mark.anyio
async def test_accountant_is_refused_when_reversing_a_payment(monkeypatch):
    as_role(monkeypatch, fees, UserRole.ACCOUNTANT)
    with pytest.raises(HTTPException) as e:
        await fees.reverse_payment("pay_1", FakeRequest({"reason": "wrong student"}))
    assert e.value.status_code == 403


@pytest.mark.anyio
async def test_a_reason_is_required_to_reverse(monkeypatch):
    as_role(monkeypatch, fees, UserRole.ADMIN)
    with pytest.raises(HTTPException) as e:
        await fees.reverse_payment("pay_1", FakeRequest({"reason": " "}))
    assert e.value.status_code == 400


def test_payment_shares_come_from_the_recorded_allocations():
    pay = {"payment_id": "p1", "amount": 1500.0}
    entries = [{"ledger_id": "a", "payment_allocations": [{"payment_id": "p1", "amount": 1000.0}, {"payment_id": "p0", "amount": 200.0}]},
               {"ledger_id": "b", "payment_allocations": [{"payment_id": "p1", "amount": 500.0}]}]
    assert fees._payment_shares(pay, entries) == {"a": 1000.0, "b": 500.0}


def test_payment_shares_for_an_old_single_fee_payment_without_allocations():
    assert fees._payment_shares({"payment_id": "p1", "amount": 450.0}, [{"ledger_id": "a"}]) == {"a": 450.0}


def test_payment_shares_refuse_when_the_split_cannot_be_known():
    pay = {"payment_id": "p1", "amount": 900.0}
    entries = [{"ledger_id": "a", "net_amount": 500.0, "status": "paid"}, {"ledger_id": "b", "net_amount": 600.0, "status": "pending"}]
    with pytest.raises(HTTPException) as e:
        fees._payment_shares(pay, entries)
    assert e.value.status_code == 409
