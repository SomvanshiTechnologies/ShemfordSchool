"""Editing a student: malformed emails are refused BEFORE anything is saved; a clash with another account is refused
before the save too; valid emails still go through and are copied to the linked login account."""
import asyncio
import os
import sys

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_db")

from models import UserRole  # noqa: E402
from routes import students  # noqa: E402
from tests.test_accountant_rules import FakeRequest, as_role  # noqa: E402


class _Coll:
    def __init__(self, doc=None, clash=None):
        self.doc, self.clash, self.updates = doc, clash, []

    async def find_one(self, flt=None, *a, **k):
        # users collection: a clash exists only when asked about the clashing email
        flt = flt or {}
        if self.clash is not None:
            return dict(self.clash) if flt.get("email") == self.clash["email"] else None
        ne = (flt.get("user_id") or {}).get("$ne") if isinstance(flt.get("user_id"), dict) else None
        if self.doc and ne is not None and self.doc.get("user_id") == ne:
            return None          # "someone other than this user": the user's own row does not count
        return dict(self.doc) if self.doc else None

    async def update_one(self, flt, upd, **k):
        self.updates.append(upd)
        if self.doc and "$set" in upd:
            self.doc.update(upd["$set"])

    async def update_many(self, *a, **k):
        return None


class _Db:
    def __init__(self, student, clash=None):
        self.students = _Coll(student)
        self.users = _Coll(clash=clash) if clash else _Coll({"user_id": "u1", "email": "old@example.com"})
        self.users.__class__ = _Coll
        self.student_ledger = _Coll()
        self.fee_payments = _Coll()


async def _noop(*a, **k):
    return None


def _student():
    return {"student_id": "s1", "user_id": "u1", "is_active": True, "academic_year": "2026-2027", "first_name": "Toast",
            "last_name": "Check", "class_name": "5th", "section": "Blue", "phone": "9876500277", "address": "x", "email": "old@example.com"}


def _edit(monkeypatch, body, role=UserRole.ADMIN, clash=None):
    db = _Db(_student(), clash)
    monkeypatch.setattr(students, "db", db)
    monkeypatch.setattr(students, "create_audit_log", _noop)
    import routes.fees as fees
    monkeypatch.setattr(fees, "ensure_session_writable", _noop)
    as_role(monkeypatch, students, role)
    out = asyncio.run(students.update_student("s1", FakeRequest(body)))
    return db, out


@pytest.mark.parametrize("bad", ["not-an-email", "student@gmail", "@gmail.com", "a@b..c", "a b@x.com", "student@gmail.", "a@b.c"])
def test_malformed_email_is_refused_and_nothing_is_saved(monkeypatch, bad):
    db = _Db(_student())
    monkeypatch.setattr(students, "db", db)
    monkeypatch.setattr(students, "create_audit_log", _noop)
    import routes.fees as fees
    monkeypatch.setattr(fees, "ensure_session_writable", _noop)
    as_role(monkeypatch, students, UserRole.ADMIN)
    with pytest.raises(HTTPException) as e:
        asyncio.run(students.update_student("s1", FakeRequest({"email": bad})))
    assert e.value.status_code == 400 and "valid email" in e.value.detail
    assert db.students.updates == [] and db.users.updates == []          # no write to the student or the login account


def test_father_email_is_validated_too(monkeypatch):
    db = _Db(_student())
    monkeypatch.setattr(students, "db", db)
    as_role(monkeypatch, students, UserRole.ADMIN)
    import routes.fees as fees
    monkeypatch.setattr(fees, "ensure_session_writable", _noop)
    with pytest.raises(HTTPException) as e:
        asyncio.run(students.update_student("s1", FakeRequest({"parent_email": "dad@gmail"})))
    assert e.value.status_code == 400 and "Father/Guardian email" in e.value.detail and db.students.updates == []


def test_valid_email_is_saved_and_copied_to_the_login_account(monkeypatch):
    db, out = _edit(monkeypatch, {"email": "  Student@Gmail.com "})
    assert db.students.doc["email"] == "Student@Gmail.com"                   # trimmed
    assert db.users.updates and db.users.updates[0]["$set"]["email"] == "student@gmail.com"   # login id is lowercased


def test_blank_email_is_allowed(monkeypatch):
    db, _ = _edit(monkeypatch, {"email": "", "phone": "9876500278"})
    assert db.students.doc["phone"] == "9876500278"


def test_accountant_gets_the_same_validation(monkeypatch):
    db = _Db(_student())
    monkeypatch.setattr(students, "db", db)
    import routes.fees as fees
    monkeypatch.setattr(fees, "ensure_session_writable", _noop)
    as_role(monkeypatch, students, UserRole.ACCOUNTANT)
    with pytest.raises(HTTPException) as e:
        asyncio.run(students.update_student("s1", FakeRequest({"email": "not-an-email"})))
    assert e.value.status_code == 400 and db.students.updates == []


def test_email_used_by_another_account_is_refused_before_saving(monkeypatch):
    db = _Db(_student(), clash={"user_id": "someone_else", "email": "taken@example.com"})
    monkeypatch.setattr(students, "db", db)
    monkeypatch.setattr(students, "create_audit_log", _noop)
    import routes.fees as fees
    monkeypatch.setattr(fees, "ensure_session_writable", _noop)
    as_role(monkeypatch, students, UserRole.ADMIN)
    with pytest.raises(HTTPException) as e:
        asyncio.run(students.update_student("s1", FakeRequest({"email": "taken@example.com"})))
    assert e.value.status_code == 400 and "already used" in e.value.detail
    assert db.students.updates == []          # previously the email was saved first and the error came afterwards
