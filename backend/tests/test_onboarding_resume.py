"""Admission drafts: resuming your own draft saves the latest details into it, others are still refused, and a paid or
completed admission cannot be discarded."""
import asyncio
import os
import sys

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_db")

from models import UserRole  # noqa: E402
from routes import onboarding  # noqa: E402
from tests.test_accountant_rules import FakeRequest, as_role  # noqa: E402


class _Onb:
    def __init__(self, docs): self.docs = docs; self.inserted = []; self.updates = []

    async def find_one(self, flt, proj=None):
        for d in self.docs:
            if all(_match(d, k, v) for k, v in flt.items()):
                return dict(d)
        return None

    async def update_one(self, flt, upd):
        self.updates.append((flt, upd))
        for d in self.docs:
            if d.get("onboarding_id") == flt.get("onboarding_id"):
                d.update(upd.get("$set", {}))

    async def insert_one(self, doc): self.inserted.append(doc); self.docs.append(dict(doc))


def _match(d, k, v):
    if isinstance(v, dict) and "$nin" in v:
        return d.get(k) not in v["$nin"]
    return d.get(k) == v


class _Students:
    async def find_one(self, *a, **k): return None


class _Db:
    def __init__(self, docs): self.onboarding = _Onb(docs); self.students = _Students()


async def _noop(*a, **k): return None


def _draft(**kw):
    return {"onboarding_id": "onb_1", "first_name": "Edit", "last_name": "Resume", "date_of_birth": "2016-09-09", "gender": "male",
            "phone": "9876500201", "address": "Old address", "status": "draft", "created_by": "u_admin", **kw}


def _body(**kw):
    return {"first_name": "Edit", "last_name": "Resume", "gender": "male", "date_of_birth": "2016-09-09",
            "phone": "9876500201", "address": "Old address", **kw}


def _setup(monkeypatch, docs, role=UserRole.ADMIN):
    monkeypatch.setattr(onboarding, "db", _Db(docs))
    monkeypatch.setattr(onboarding, "create_audit_log", _noop)
    as_role(monkeypatch, onboarding, role)


def test_resuming_own_draft_saves_the_latest_details_and_creates_no_second_record(monkeypatch):
    _setup(monkeypatch, [_draft(status="class_selected", class_name="5th")])
    out = asyncio.run(onboarding.start_onboarding(FakeRequest(_body(phone="9876500299", address="NEW address", parent_phone="9876500088"))))
    assert out["resumed"] is True and out["onboarding_id"] == "onb_1"
    assert out["phone"] == "9876500299" and out["address"] == "NEW address" and out["parent_phone"] == "9876500088"
    assert out["class_name"] == "5th" and out["status"] == "class_selected"          # class already chosen: kept
    assert onboarding.db.onboarding.inserted == []                                    # no duplicate record


def test_another_user_is_still_refused(monkeypatch):
    _setup(monkeypatch, [_draft(created_by="someone_else")])
    with pytest.raises(HTTPException) as e:
        asyncio.run(onboarding.start_onboarding(FakeRequest(_body())))
    assert e.value.status_code == 400 and "already exists" in e.value.detail


def test_resume_still_validates_the_details(monkeypatch):
    _setup(monkeypatch, [_draft()])
    with pytest.raises(HTTPException) as e:
        asyncio.run(onboarding.start_onboarding(FakeRequest(_body(phone="123"))))
    assert e.value.status_code == 400


def _cancel(monkeypatch, doc, role=UserRole.ADMIN):
    _setup(monkeypatch, [doc], role)
    return asyncio.run(onboarding.cancel_onboarding("onb_1", FakeRequest()))


def test_draft_can_be_discarded_and_is_kept_as_rejected(monkeypatch):
    out = _cancel(monkeypatch, _draft())
    assert out["message"] == "Admission discarded"
    assert onboarding.db.onboarding.docs[0]["status"] == "rejected"


def test_paid_admission_cannot_be_discarded(monkeypatch):
    with pytest.raises(HTTPException) as e:
        _cancel(monkeypatch, _draft(admission_fee_paid=True, admission_fee_receipt="REC/1"))
    assert e.value.status_code == 409 and "already been paid" in e.value.detail and "REC/1" in e.value.detail
    assert onboarding.db.onboarding.docs[0]["status"] == "draft"


def test_completed_admission_cannot_be_discarded(monkeypatch):
    with pytest.raises(HTTPException) as e:
        _cancel(monkeypatch, _draft(status="completed"))
    assert e.value.status_code == 400 and onboarding.db.onboarding.docs[0]["status"] == "completed"


def test_accountant_cannot_discard_someone_elses_draft(monkeypatch):
    with pytest.raises(HTTPException) as e:
        _cancel(monkeypatch, _draft(created_by="u_admin"), role=UserRole.ACCOUNTANT)
    assert e.value.status_code == 403
