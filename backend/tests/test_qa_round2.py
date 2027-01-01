"""Regression tests for the QA-round-2 fixes: teacher access scope, bulk WEB toggle, reversal numbering, payroll (LWP, edit,
bank masking), attendance confirmation, holiday index, announcements, password policy, private uploads."""
import asyncio
import os
import sys

import pytest
from fastapi import HTTPException, Response

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_db")

from models import UserRole  # noqa: E402
from routes import students, fees, payroll, attendance, announcements, utilities  # noqa: E402
import auth_utils  # noqa: E402
import db_init  # noqa: E402
import security  # noqa: E402
from tests.test_accountant_rules import FakeRequest, as_role  # noqa: E402


async def _noop(*a, **k):
    return None


def run(coro):
    return asyncio.run(coro)


class Cur:
    def __init__(self, rows): self.rows = list(rows)
    def sort(self, *a, **k): return self
    def skip(self, *a, **k): return self
    def limit(self, *a, **k): return self
    async def to_list(self, n=None): return list(self.rows)
    def __aiter__(self):
        self._i = iter(self.rows)
        return self
    async def __anext__(self):
        try:
            return next(self._i)
        except StopIteration:
            raise StopAsyncIteration


# ───────────────────────────── QA-014: a teacher only sees their own classes, and no fee data ─────────────────────────────

class _StudentsColl:
    def __init__(self, rows): self.rows, self.count_q, self.find_q, self.find_proj = rows, None, None, None
    async def count_documents(self, q): self.count_q = q; return len(self.rows)
    def find(self, q, proj=None): self.find_q, self.find_proj = q, proj; return Cur(self.rows)


def _list_students(monkeypatch, user_role, scope_conditions, **kw):
    coll = _StudentsColl([{"student_id": "s1", "first_name": "A"}])
    monkeypatch.setattr(students, "db", type("D", (), {"students": coll})())
    as_role(monkeypatch, students, user_role)

    async def scope(_uid): return scope_conditions
    async def sess(user, request, ay=None, **k): return None
    monkeypatch.setattr(students, "teacher_student_scope", scope)
    monkeypatch.setattr(students, "enforce_session_scope", sess)
    req = FakeRequest()
    asyncio.run(students.get_students(req, Response(), **kw))
    return coll


def test_teacher_query_always_carries_their_class_scope_even_with_search_and_class_filter(monkeypatch):
    scope = [{"class_name": "5th", "$or": [{"section": "Blue"}]}]
    coll = _list_students(monkeypatch, UserRole.TEACHER, scope, search="Alpha", class_name="6th", section="Red")
    q = coll.find_q
    assert "$and" in q and {"$or": scope} in q["$and"]          # the scope is ANDed: search / class filter cannot replace it


def test_teacher_with_no_classes_gets_an_empty_scope_not_everyone(monkeypatch):
    coll = _list_students(monkeypatch, UserRole.TEACHER, [])
    assert {"$or": [{"student_id": {"$in": []}}]} in coll.find_q["$and"]       # matches nobody


def test_teacher_gets_no_fee_or_login_fields_and_cannot_filter_by_fee(monkeypatch):
    coll = _list_students(monkeypatch, UserRole.TEACHER, [{"class_name": "5th", "section": "Blue"}], fee_status="overdue")
    for f in ("fee_status", "is_sibling", "sibling_student_id", "web_login_enabled", "app_locked"):
        assert f not in coll.find_proj
    assert "fee_status" not in str(coll.find_q)                                  # the fee filter is ignored for teachers


def test_admin_and_accountant_still_get_fee_status_and_no_scope(monkeypatch):
    for role in (UserRole.ADMIN, UserRole.ACCOUNTANT):
        coll = _list_students(monkeypatch, role, [], fee_status="overdue")
        assert "fee_status" in coll.find_proj and coll.find_q.get("fee_status") == "overdue" and "$and" not in coll.find_q


def test_strip_private_fields_only_for_teachers():
    rec = {"fee_status": "overdue", "is_sibling": True, "web_login_enabled": True, "first_name": "A"}
    assert "fee_status" not in auth_utils.strip_student_private_fields(dict(rec), {"role": "teacher"})
    assert "fee_status" in auth_utils.strip_student_private_fields(dict(rec), {"role": "parent"})
    assert "fee_status" in auth_utils.strip_student_private_fields(dict(rec), {"role": "accountant"})


def test_teacher_can_see_only_students_of_their_sections(monkeypatch):
    async def scope(_): return [{"class_name": "5th", "$or": [{"section": "Blue"}, {"stream": {"$regex": "^Blue$", "$options": "i"}}]}]
    monkeypatch.setattr(auth_utils, "teacher_student_scope", scope)
    assert run(auth_utils.teacher_can_see_student("t1", {"class_name": "5th", "section": "Blue"})) is True
    assert run(auth_utils.teacher_can_see_student("t1", {"class_name": "5th", "section": "Red"})) is False
    assert run(auth_utils.teacher_can_see_student("t1", {"class_name": "6th", "section": "Blue"})) is False


# ───────────────────────────── QA-015: bulk WEB toggle never means "everyone" ─────────────────────────────

class _Upd:
    def __init__(self): self.calls = []
    async def update_many(self, q, u):
        self.calls.append(q)
        return type("R", (), {"modified_count": 2, "matched_count": 2})()


def _bulk(monkeypatch, body):
    coll = _Upd()
    monkeypatch.setattr(students, "db", type("D", (), {"students": coll})())
    monkeypatch.setattr(students, "create_audit_log", _noop)
    as_role(monkeypatch, students, UserRole.ADMIN)
    out = run(students.bulk_toggle_web_login(FakeRequest(body)))
    return coll, out


@pytest.mark.parametrize("body", [{"web_login_enabled": True}, {"web_login_enabled": True, "student_ids": []},
                                  {"web_login_enabled": True, "student_ids": None}, {"web_login_enabled": True, "student_ids": "s1"},
                                  {"web_login_enabled": True, "student_ids": ["s1", ""]}, {"web_login_enabled": True, "student_ids": [1, 2]}])
def test_bulk_web_toggle_refuses_a_missing_or_empty_list(monkeypatch, body):
    coll = _Upd()
    monkeypatch.setattr(students, "db", type("D", (), {"students": coll})())
    as_role(monkeypatch, students, UserRole.ADMIN)
    with pytest.raises(HTTPException) as e:
        run(students.bulk_toggle_web_login(FakeRequest(body)))
    assert e.value.status_code == 400 and coll.calls == []                       # nothing was updated


def test_bulk_web_toggle_changes_exactly_the_named_students(monkeypatch):
    coll, out = _bulk(monkeypatch, {"web_login_enabled": False, "student_ids": ["s1", "s2", "s1"]})
    assert coll.calls == [{"student_id": {"$in": ["s1", "s2"]}}] and out["requested"] == 2


def test_bulk_web_toggle_has_an_upper_limit(monkeypatch):
    coll = _Upd()
    monkeypatch.setattr(students, "db", type("D", (), {"students": coll})())
    as_role(monkeypatch, students, UserRole.ADMIN)
    with pytest.raises(HTTPException):
        run(students.bulk_toggle_web_login(FakeRequest({"web_login_enabled": True, "student_ids": [f"s{i}" for i in range(501)]})))
    assert coll.calls == []


# ───────────────────────────── QA-002: every reversal of one receipt gets its own number ─────────────────────────────

class _Pay:
    def __init__(self, rows): self.rows = rows
    async def find_one(self, q, proj=None):
        for r in self.rows:
            if all(r.get(k) == v for k, v in q.items() if not isinstance(v, dict)):
                return dict(r)
    async def count_documents(self, q):
        return sum(1 for r in self.rows if all(r.get(k) == v for k, v in q.items()))
    async def insert_one(self, doc, session=None):
        if any(r.get("receipt_number") == doc.get("receipt_number") for r in self.rows):
            raise RuntimeError("E11000 duplicate key: receipt_number")        # the real unique index
        self.rows.append(dict(doc))
    async def update_one(self, q, u, session=None):
        for r in self.rows:
            if all(r.get(k) == v for k, v in q.items()):
                r.update(u.get("$set", {}))
                for k, v in (u.get("$addToSet") or {}).items():
                    r.setdefault(k, []).extend(v["$each"])


class _Ledger:
    def __init__(self, rows): self.rows = rows
    def find(self, q, proj=None):
        ids = q["ledger_id"]["$in"]
        return Cur([dict(r) for r in self.rows if r["ledger_id"] in ids])
    async def bulk_write(self, ops, session=None):
        for op in ops:
            doc = next(r for r in self.rows if r["ledger_id"] == op._filter["ledger_id"])
            doc.update(op._doc.get("$set", {}))
            pull = (op._doc.get("$pull") or {}).get("payment_allocations")
            if pull:
                doc["payment_allocations"] = [a for a in doc.get("payment_allocations", []) if a["payment_id"] != pull["payment_id"]]


class _Counters:
    def __init__(self): self.d = {}
    async def update_one(self, q, u, upsert=False):
        row = self.d.setdefault(q["_id"], 0)
        if "$max" in u: self.d[q["_id"]] = max(row, u["$max"]["seq"])
    async def find_one_and_update(self, q, u, return_document=None):
        self.d[q["_id"]] = self.d.get(q["_id"], 0) + u["$inc"]["seq"]
        return {"seq": self.d[q["_id"]]}


class _NoTxnClient:
    async def start_session(self): raise RuntimeError("standalone mongo: no transactions")


def _receipt_db(n_fees=3):
    ledger = [{"ledger_id": f"l{i}", "student_id": "s1", "status": "paid", "net_amount": 1000.0, "amount_paid": 1000.0,
               "due_date": "2027-01-10", "payment_allocations": [{"payment_id": "p1", "amount": 1000.0}]} for i in range(n_fees)]
    pays = [{"payment_id": "p1", "student_id": "s1", "amount": 1000.0 * n_fees, "receipt_number": "REC/2026-27/0085",
             "installment_ids": [e["ledger_id"] for e in ledger], "payment_method": "cash", "academic_year": "2026-2027"}]
    return type("D", (), {"fee_payments": _Pay(pays), "student_ledger": _Ledger(ledger), "counters": _Counters()})(), pays, ledger


def _reverse(monkeypatch, db, ledger_ids):
    monkeypatch.setattr(fees, "db", db)
    monkeypatch.setattr(fees, "mongo_client", _NoTxnClient())
    monkeypatch.setattr(fees, "create_audit_log", _noop)
    monkeypatch.setattr(fees, "refresh_overdue_for_student", _noop)
    as_role(monkeypatch, fees, UserRole.ADMIN)
    return run(fees.reverse_payment("p1", FakeRequest({"reason": "QA test", "ledger_ids": ledger_ids})))


def test_three_fees_of_one_receipt_can_be_reversed_one_after_another(monkeypatch):
    db, pays, ledger = _receipt_db(3)
    for i in range(3):
        _reverse(monkeypatch, db, [f"l{i}"])
    revs = sorted(p["receipt_number"] for p in pays if p.get("reversal_of"))
    assert revs == ["REV-REC/2026-27/0085-01", "REV-REC/2026-27/0085-02", "REV-REC/2026-27/0085-03"]
    assert all(e["status"] == "pending" for e in ledger)                      # all three fees are unpaid again
    assert pays[0].get("reversed") is True and pays[0]["reversed_amount"] == 3000.0


def test_reversing_the_same_fee_twice_is_still_refused(monkeypatch):
    db, pays, _ = _receipt_db(2)
    _reverse(monkeypatch, db, ["l0"])
    with pytest.raises(HTTPException) as e:
        _reverse(monkeypatch, db, ["l0"])
    assert e.value.status_code == 409 and len([p for p in pays if p.get("reversal_of")]) == 1


def test_numbering_continues_after_an_older_unsuffixed_reversal(monkeypatch):
    db, pays, _ = _receipt_db(3)
    pays.append({"payment_id": "rev_old", "reversal_of": "p1", "receipt_number": "REV-REC/2026-27/0085", "amount": -1000.0})
    pays[0]["reversed_amount"] = 1000.0
    db.student_ledger.rows[0].update({"status": "pending", "amount_paid": 0.0, "payment_allocations": []})
    _reverse(monkeypatch, db, ["l1"])
    assert "REV-REC/2026-27/0085-02" in [p["receipt_number"] for p in pays]


# ───────────────────────────── QA-004 / QA-005: payroll LWP and edit deductions ─────────────────────────────

EMP = {"employee_id": "E1", "monthly_salary": 25000}


def test_lwp_days_reduce_the_salary():
    calc = payroll.calculate_payroll(EMP, 1, 2027, lwp_days=3)
    assert calc["lwp_days"] == 3 and calc["lwp_deduction"] == round(3 * 25000 / 31, 2)
    assert calc["net_salary"] == round(25000 - calc["lwp_deduction"] - 1800, 2)
    assert payroll.calculate_payroll(EMP, 1, 2027)["net_salary"] == 23200.0     # unchanged without LWP


def test_generate_rejects_lwp_outside_the_month(monkeypatch):
    as_role(monkeypatch, payroll, UserRole.ADMIN)
    for bad in (-1, 32):
        with pytest.raises(HTTPException) as e:
            run(payroll.generate_payroll(payroll.GeneratePayrollRequest(month=1, year=2027, lwp_days=bad), FakeRequest(), type("B", (), {"add_task": lambda *a, **k: None})()))
        assert e.value.status_code == 400 and "31" in e.value.detail


class _PayrollColl:
    def __init__(self, rec): self.rec = rec
    async def find_one(self, q, proj=None): return dict(self.rec)
    async def update_one(self, q, u): self.rec.update(u["$set"])


def _draft():
    return {"payroll_id": "pay1", "status": "draft", "gross_salary": 25000.0, "per_day_salary": 806.45, "working_days": 31,
            "lwp_days": 0.0, "pf_deduction": 1800.0, "esi_deduction": 0.0, "tds_deduction": 0.0, "other_deductions": 0.0,
            "net_salary": 23200.0, "bank_account_number": "123456789012", "bank_ifsc": "SBIN0001234"}


def _patch(monkeypatch, body, role=UserRole.ADMIN):
    coll = _PayrollColl(_draft())
    monkeypatch.setattr(payroll, "db", type("D", (), {"payroll": coll})())
    monkeypatch.setattr(payroll, "create_audit_log", _noop)
    as_role(monkeypatch, payroll, role)
    return run(payroll.update_payroll("pay1", payroll.UpdatePayrollRequest(**body), FakeRequest()))


def test_edit_deductions_recalculates_the_net_salary(monkeypatch):
    out = _patch(monkeypatch, {"lwp_days": 2, "tds_deduction": 500})
    assert out["lwp_deduction"] == round(2 * 806.45, 2)
    assert out["total_deductions"] == round(2 * 806.45 + 1800 + 500, 2) == 3912.9
    assert out["net_salary"] == 21087.1 and out["present_days"] == 29


def test_edit_deductions_validations(monkeypatch):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        payroll.UpdatePayrollRequest(other_deductions=-100)                   # a negative deduction would raise the salary
    with pytest.raises(HTTPException) as e:
        _patch(monkeypatch, {"lwp_days": 40})
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        _patch(monkeypatch, {"other_deductions": 30000})
    assert e.value.status_code == 400 and "more than the gross" in e.value.detail


def test_the_accountant_can_edit_deductions(monkeypatch):
    assert _patch(monkeypatch, {"tds_deduction": 100}, role=UserRole.ACCOUNTANT)["net_salary"] == 23100.0


# ───────────────────────────── QA-007: bank account numbers are masked ─────────────────────────────

def test_mask_account_number():
    assert security.mask_account_number("123456789012") == "XXXXXXXX9012"
    assert security.mask_account_number("1234") == "1234" and security.mask_account_number(None) == ""


def test_payroll_api_records_never_carry_the_full_account_number():
    out = payroll._public_payroll(_draft())
    assert "bank_account_number" not in out and out["bank_account_masked"] == "XXXXXXXX9012" and out["bank_account_last4"] == "9012"
    new = payroll._public_payroll({"bank_account_last4": "4321"})
    assert new["bank_account_masked"] == "XXXXXXXX4321"


def test_new_payroll_rows_store_only_the_last_four_digits():
    from models import PayrollRecord
    r = PayrollRecord(employee_id="E1", month=1, year=2027, month_year="2027-01", generated_by="u", bank_account_number=None,
                      bank_account_last4="9012", **payroll.calculate_payroll(EMP, 1, 2027))
    dumped = r.model_dump()
    assert dumped["bank_account_number"] is None and dumped["bank_account_last4"] == "9012"


def test_accountant_gets_masked_numbers_from_the_employee_api():
    from routes import employees
    emp = {"bank_account_number": "123456789012"}
    assert employees._bank_view(dict(emp), {"role": "accountant"})["bank_account_number"] == "XXXXXXXX9012"
    assert employees._bank_view(dict(emp), {"role": "admin"})["bank_account_number"] == "123456789012"


# ───────────────────────────── QA-006: unmarked students need an explicit confirmation ─────────────────────────────

class _AttColl:
    def __init__(self): self.saved = []
    async def find_one(self, *a, **k): return None
    async def update_one(self, q, u, upsert=False): self.saved.append((q, u["$set"]))


class _AttStudents:
    def __init__(self, roster): self.roster = roster
    def find(self, q, proj=None): return Cur(self.roster)
    async def find_one(self, q, proj=None):
        return next((dict(s, is_active=True) for s in self.roster if s["student_id"] == q.get("student_id")), None)


def _submit(monkeypatch, marked, flag=None, n=7):
    roster = [{"student_id": f"s{i}", "first_name": f"S{i}", "last_name": "X", "admission_date": "2026-05-01"} for i in range(n)]
    att = _AttColl()
    db = type("D", (), {"students": _AttStudents(roster), "attendance": att, "holidays": _AttColl(),
                        "attendance_sessions": _AttColl()})()
    monkeypatch.setattr(attendance, "db", db)
    monkeypatch.setattr(attendance, "create_audit_log", _noop)
    monkeypatch.setattr(attendance, "notify_absent_parents", _noop)
    import routes.fees as f
    monkeypatch.setattr(f, "ensure_session_writable", _noop)
    as_role(monkeypatch, attendance, UserRole.ADMIN)
    body = {"class_name": "5th", "section": "Blue", "date": "2027-01-01",
            "records": [{"entity_id": f"s{i}", "status": s} for i, s in marked.items()]}
    if flag is not None:
        body["mark_unmarked_absent"] = flag
    return att, run(attendance.submit_attendance(FakeRequest(body)))


def test_submit_with_unmarked_students_is_refused_and_saves_nothing(monkeypatch):
    att = None
    with pytest.raises(HTTPException) as e:
        att, _ = _submit(monkeypatch, {0: "present"})
    assert e.value.status_code == 409 and e.value.detail["code"] == "unmarked_students" and e.value.detail["count"] == 6


def test_confirmed_submit_marks_exactly_the_unmarked_ones_absent(monkeypatch):
    att, out = _submit(monkeypatch, {0: "present"}, flag=True)
    assert out["present"] == 1 and out["absent"] == 6
    statuses = {q["entity_id"]: u["status"] for q, u in att.saved}
    assert statuses["s0"] == "present" and all(statuses[f"s{i}"] == "absent" for i in range(1, 7))


def test_fully_marked_class_needs_no_confirmation(monkeypatch):
    att, out = _submit(monkeypatch, {i: "present" for i in range(7)})
    assert out["present"] == 7 and out["absent"] == 0


# ───────────────────────────── QA-009: holidays can be removed again and again ─────────────────────────────

class _HolColl:
    def __init__(self): self.dropped, self.created = [], []
    async def index_information(self): return {"date_1_is_active_1": {"key": [("date", 1), ("is_active", 1)], "unique": True}}
    async def drop_index(self, name): self.dropped.append(name)
    async def create_index(self, keys, **kw): self.created.append((keys, kw))


def test_holiday_unique_index_becomes_partial_on_active_only():
    coll = _HolColl()
    run(db_init._fix_holiday_index(type("D", (), {"holidays": coll})()))
    assert coll.dropped == ["date_1_is_active_1"]
    keys, kw = coll.created[0]
    assert keys == [("date", 1)] and kw["unique"] is True and kw["partialFilterExpression"] == {"is_active": True}


def test_holiday_index_fix_is_idempotent_when_already_partial():
    coll = _HolColl()
    async def info(): return {"holiday_date_active_uniq": {"partialFilterExpression": {"is_active": True}}}
    coll.index_information = info
    run(db_init._fix_holiday_index(type("D", (), {"holidays": coll})()))
    assert coll.dropped == []


# ───────────────────────────── QA-016: editing an announcement keeps its audience ─────────────────────────────

class _AnnColl:
    def __init__(self, doc): self.doc = doc
    async def find_one(self, q, proj=None): return dict(self.doc)
    async def update_one(self, q, u): self.doc.update(u["$set"])


def _edit_ann(monkeypatch, body):
    doc = {"announcement_id": "a1", "title": "Staff meeting", "target_type": "audience", "target_audiences": ["teacher"],
           "target_value": None, "created_by": "u1", "is_active": True, "academic_year": "2026-2027"}
    monkeypatch.setattr(announcements, "db", type("D", (), {"announcements": _AnnColl(doc)})())
    monkeypatch.setattr(announcements, "create_audit_log", _noop)
    as_role(monkeypatch, announcements, UserRole.ADMIN)
    return run(announcements.update_announcement("a1", FakeRequest(body)))


def test_title_edit_leaves_the_audience_untouched(monkeypatch):
    out = _edit_ann(monkeypatch, {"title": "Staff meeting (moved)", "content": "10 AM"})
    assert out["title"] == "Staff meeting (moved)" and out["target_type"] == "audience" and out["target_audiences"] == ["teacher"]


def test_an_edit_cannot_overwrite_protected_fields(monkeypatch):
    out = _edit_ann(monkeypatch, {"title": "x", "created_by": "attacker", "is_active": False, "announcement_id": "zzz", "academic_year": "1999-2000"})
    assert out["created_by"] == "u1" and out["is_active"] is True and out["announcement_id"] == "a1" and out["academic_year"] == "2026-2027"


def test_audience_changes_only_when_sent(monkeypatch):
    out = _edit_ann(monkeypatch, {"target_type": "all", "target_value": None, "target_audiences": None})
    assert out["target_type"] == "all" and out["target_audiences"] is None


# ───────────────────────────── QA-012: password policy ─────────────────────────────

@pytest.mark.parametrize("pw", ["aaaaaaaa", "12345678", "abcdefgh", "password1", "Passw0rd!123", "qwerty123", "11111111", "short1!",
                                "onlyletters", "Toast2027!x"])
def test_weak_or_short_passwords_are_rejected(pw):
    assert security.password_policy_error(pw, "toast@example.com", "Toast Check") is not None


@pytest.mark.parametrize("pw", ["Qx7#mLp2vR", "Summer2027", "blue-Tiger-42", "Rk9!wqZ4"])
def test_reasonable_passwords_are_accepted(pw):
    assert security.password_policy_error(pw, "teacher@example.com", "Some Teacher") is None


def test_password_may_not_contain_the_users_email_name_or_name():
    assert "email" in security.password_policy_error("toast.check9", "toast.check@gmail.com", None)
    assert "name" in security.password_policy_error("Mariaxyz123", None, "Maria Gomez")


# ───────────────────────────── QA-010: uploaded files are private ─────────────────────────────

def test_uploads_are_not_served_publicly():
    from middleware import rbac
    assert not any(p.startswith("/uploads") for p in rbac._PUBLIC_PREFIXES)
    src = open(os.path.join(os.path.dirname(os.path.dirname(__file__)), "server.py"), encoding="utf-8").read()
    assert 'app.mount("/uploads"' not in src.replace("# NOT mounted", "")


class _Many:
    def __init__(self, rows): self.rows = rows
    def find(self, q, proj=None): return Cur(self.rows)
    async def find_one(self, q, proj=None): return dict(self.rows[0]) if self.rows else None


def _files_db(docs=None, student=None, syllabus=None, upload=None, onboarding=None):
    return type("D", (), {"student_documents": _Many(docs or []), "students": _Many([student] if student else []),
                          "syllabus": _Many([syllabus] if syllabus else []), "file_uploads": _Many([upload] if upload else []),
                          "onboarding": _Many([onboarding] if onboarding else [])})()


def _can(monkeypatch, user, **kw):
    monkeypatch.setattr(utilities, "db", _files_db(**kw))
    return run(utilities.can_view_file(user, "abc.pdf"))


def test_student_document_visible_to_its_student_and_parent_only(monkeypatch):
    doc = [{"student_id": "s1", "file_url": "http://x/uploads/abc.pdf"}]
    stu = {"student_id": "s1", "user_id": "u_stu", "parent_id": "u_par"}
    assert _can(monkeypatch, {"role": "student", "user_id": "u_stu"}, docs=doc, student=stu) is True
    assert _can(monkeypatch, {"role": "parent", "user_id": "u_par"}, docs=doc, student=stu) is True
    assert _can(monkeypatch, {"role": "student", "user_id": "someone_else"}, docs=doc, student=stu) is False
    assert _can(monkeypatch, {"role": "parent", "user_id": "other_parent"}, docs=doc, student=stu) is False
    assert _can(monkeypatch, {"role": "admin", "user_id": "a"}, docs=doc, student=stu) is True
    assert _can(monkeypatch, {"role": "accountant", "user_id": "c"}, docs=doc, student=stu) is True


def test_teacher_sees_a_document_only_for_students_in_their_classes(monkeypatch):
    doc = [{"student_id": "s1", "file_url": "/uploads/abc.pdf"}]
    stu = {"student_id": "s1", "class_name": "5th", "section": "Blue"}
    async def yes(uid, s): return s["section"] == "Blue"
    monkeypatch.setattr(auth_utils, "teacher_can_see_student", yes)
    assert _can(monkeypatch, {"role": "teacher", "user_id": "t"}, docs=doc, student=stu) is True
    async def no(uid, s): return False
    monkeypatch.setattr(auth_utils, "teacher_can_see_student", no)
    assert _can(monkeypatch, {"role": "teacher", "user_id": "t"}, docs=doc, student=stu) is False


def test_unattached_file_belongs_to_its_uploader_admin_and_accountant(monkeypatch):
    up = {"filename": "abc.pdf", "uploaded_by": "u_up"}
    assert _can(monkeypatch, {"role": "teacher", "user_id": "u_up"}, upload=up) is True
    assert _can(monkeypatch, {"role": "teacher", "user_id": "u_other"}, upload=up) is False
    assert _can(monkeypatch, {"role": "parent", "user_id": "u_p"}, upload=up) is False
    assert _can(monkeypatch, {"role": "accountant", "user_id": "c"}) is True          # orphan file: finance staff may open it
    assert _can(monkeypatch, {"role": "student", "user_id": "u_s"}) is False


def test_syllabus_files_are_visible_to_any_signed_in_user(monkeypatch):
    assert _can(monkeypatch, {"role": "student", "user_id": "u"}, syllabus={"file_url": "/uploads/abc.pdf"}) is True
