"""More fee reports, built on the same data and exports as Fees Collection / Due / Paid:

  online-collection            Online Fees Collection Report
  online-admission-collection  Online Admission Fees Collection Report
  daily-collection             Daily Collection (screen + Excel + PDF)
  balance                      Balance Fees Report (one row per student)
  fees-statement               Fees Statement (one student, charges / discounts / payments with a running balance)
  balance-statement            Balance Fees Statement (one student, only what is still owed)
  payroll                      Payroll Report (salary per employee per month)

Read-only: nothing here writes to a financial record. All amounts come from the same fields the rest of the app uses
(ledger net / paid / remaining balance and each payment's own allocation), so these reports agree with Collection and Due.
"""
from typing import Optional

from fastapi import HTTPException

from routes import fees as F

_OPEN = ["pending", "overdue", "partially_paid"]
# Fee heads paid at admission time (the one-time fees). Online Admission Fees Collection counts only these.
_ADMISSION_COMPONENTS = {"registration", "admission", "caution_deposit"}


def _fmt_inr_nt(v) -> str:
    """Same text as _fmt_inr, but a distinct function so the export does not add a TOTAL under this column
    (running balances and per-student closing figures are not meant to be summed)."""
    return F._fmt_inr(v)


def _is_online_method(m) -> bool:
    m = (m or "").strip().lower()
    return m == "online" or m.startswith("pos_")


def _online_part(p: dict) -> float:
    """How much of this payment came in online (gateway or card machine). Split payments count only their online part."""
    parts = p.get("split_payments")
    if isinstance(parts, dict) and parts:
        total = 0.0
        for mode, amt in parts.items():
            try:
                if _is_online_method(mode):
                    total += float(amt or 0)
            except (TypeError, ValueError):
                continue
        return round(total, 2)
    return round(float(p.get("amount") or 0), 2) if _is_online_method(p.get("payment_method")) else 0.0


async def _payments_and_entries(duration, start_date, end_date, academic_year, student_id=None, payment_method=None, collected_by=None):
    q = F._payment_date_query(duration, start_date, end_date)
    if F._collector_filter(collected_by) is not None:
        q["collected_by"] = F._collector_filter(collected_by)
    if academic_year:
        q["academic_year"] = academic_year
    if student_id:
        q["student_id"] = student_id
    if payment_method:
        q["payment_method"] = F._payment_method_filter(payment_method)
    payments = await F.db.fee_payments.find(q, {"_id": 0}).sort("payment_date", 1).to_list(50000)
    ids = list({i for p in payments for i in (p.get("installment_ids") or []) if i})
    entries = await F.db.student_ledger.find({"ledger_id": {"$in": ids}}, {"_id": 0}).to_list(200000) if ids else []
    students = await F.db.students.find({"student_id": {"$in": list({p["student_id"] for p in payments})}},
                                        F._REPORT_STUDENT_FIELDS).to_list(50000) if payments else []
    return payments, {e["ledger_id"]: e for e in entries}, {s["student_id"]: s for s in students}


def _heads_text(entries: list) -> str:
    seen = []
    for e in entries:
        label = F._category_label(e)
        if label not in seen:
            seen.append(label)
    return ", ".join(seen) or "Fees"


async def _collection_rows(duration, start_date, end_date, class_name, section, academic_year, payment_method,
                           fee_component, fee_month, student_id, mode: str, collected_by=None) -> list:
    """One row per payment. mode: 'online' | 'online_admission' | 'all'."""
    payments, by_id, smap = await _payments_and_entries(
        duration, start_date, end_date, academic_year, student_id,
        payment_method if mode == "all" else None, collected_by)
    rows = []
    for p in payments:
        s = smap.get(p["student_id"]) or {}
        if not F._rpt_student_ok(s, class_name, section):
            continue
        linked = [by_id[i] for i in (p.get("installment_ids") or []) if i in by_id]
        if fee_component:
            linked = [e for e in linked if e.get("fee_component") == fee_component]
        if fee_month:
            linked = [e for e in linked if (e.get("due_date") or "")[5:7] == fee_month]
        if (fee_component or fee_month) and not linked:
            continue
        if mode == "all":
            amount = round(sum(F._collected_by_payment(e, p.get("payment_id")) for e in linked), 2) \
                if linked else round(float(p.get("amount") or 0), 2)
            heads = linked
        else:
            online = _online_part(p)
            if online <= 0:
                continue
            if mode == "online_admission":
                heads = [e for e in linked if e.get("fee_component") in _ADMISSION_COMPONENTS]
                if not heads:
                    continue
                paid_heads = round(sum(F._collected_by_payment(e, p.get("payment_id")) for e in heads), 2)
                total = float(p.get("amount") or 0) or 1.0
                # Only the admission heads, and for a split payment only its online share of them.
                amount = round(min(paid_heads * (online / total), paid_heads), 2)
            else:
                heads = linked
                amount = online
        if amount <= 0 and mode != "all":
            continue
        rows.append({
            "payment_date": str(p.get("payment_date", ""))[:10],
            "receipt_number": p.get("receipt_number", ""),
            "admission_number": s.get("admission_number", ""),
            "student_name": f"{s.get('first_name', '')} {s.get('last_name', '')}".strip(),
            "class_section": F._rpt_class_section(s),
            "fee_heads": _heads_text(heads),
            "payment_mode": F._payment_mode_text(p),
            "transaction_id": p.get("transaction_id") or "",
            "collected_by": p.get("collected_by_name") or p.get("collected_by") or "",
            "amount": amount,
        })
    uids = list({r["collected_by"] for r in rows if r["collected_by"]})
    if uids:
        names = await F._collector_display_names(uids)
        for r in rows:
            r["collected_by"] = names.get(r["collected_by"], r["collected_by"])
    rows.sort(key=lambda r: (r["payment_date"], r["receipt_number"]), reverse=True)
    return rows


async def _online_rows(duration="all_time", start_date=None, end_date=None, class_name=None, section=None,
                       fee_component=None, fee_month=None, student_id=None, academic_year=None, collected_by=None, **_i):
    return await _collection_rows(duration, start_date, end_date, class_name, section, academic_year, None,
                                  fee_component, fee_month, student_id, "online", collected_by)


async def _online_admission_rows(duration="all_time", start_date=None, end_date=None, class_name=None, section=None,
                                 fee_month=None, student_id=None, academic_year=None, collected_by=None, **_i):
    return await _collection_rows(duration, start_date, end_date, class_name, section, academic_year, None,
                                  None, fee_month, student_id, "online_admission", collected_by)


async def _daily_rows(duration="today", start_date=None, end_date=None, class_name=None, section=None,
                      fee_component=None, fee_month=None, payment_method=None, student_id=None, academic_year=None, collected_by=None, **_i):
    return await _collection_rows(duration, start_date, end_date, class_name, section, academic_year, payment_method,
                                  fee_component, fee_month, student_id, "all", collected_by)


# ── Balance Fees Report ───────────────────────────────────────────────────────────────────────────

async def _balance_rows(class_name=None, section=None, student_id=None, academic_year=None, student_status="active",
                        balance="owing", as_of_date=None, **_i) -> list:
    """One row per student: everything charged this session, what was discounted/fined/paid, and what is still owed.

    balance: 'owing' (default) lists only students with a balance, 'all' lists everyone with fees.
    as_of_date limits the charges to fees falling due on or before that date."""
    q: dict = {"status": {"$ne": "waived"}}
    if academic_year:
        q["academic_year"] = academic_year
    if student_id:
        q["student_id"] = student_id
    if as_of_date:
        q["due_date"] = {"$lte": as_of_date}
    entries = await F.db.student_ledger.find(q, {"_id": 0}).to_list(500000)
    if not entries:
        return []
    status = (student_status or "active").lower()
    if status not in ("active", "inactive", "all"):
        raise HTTPException(status_code=400, detail="student_status must be active, inactive or all")
    sq: dict = {"student_id": {"$in": list({e["student_id"] for e in entries})}}
    if status != "all":
        sq["is_active"] = status == "active"
    students = await F.db.students.find(sq, {**F._REPORT_STUDENT_FIELDS, "parent_phone": 1, "phone": 1,
                                             "parent_name": 1, "is_active": 1}).to_list(50000)
    smap = {s["student_id"]: s for s in students}
    agg: dict = {}
    for e in entries:
        s = smap.get(e["student_id"])
        if not s or not F._rpt_student_ok(s, class_name, section):
            continue
        a = agg.setdefault(e["student_id"], {
            "student_id": e["student_id"],
            "admission_number": s.get("admission_number", ""),
            "student_name": f"{s.get('first_name', '')} {s.get('last_name', '')}".strip(),
            "mobile": s.get("parent_phone") or s.get("phone") or "",
            "class_section": F._rpt_class_section(s),
            "student_status": "Active" if s.get("is_active") else "Inactive",
            "gross": 0.0, "discount": 0.0, "fine": 0.0, "paid": 0.0, "balance": 0.0, "oldest_due": None})
        a["gross"] += float(e.get("gross_amount") or 0)
        a["discount"] += float(e.get("concession_amount") or 0)
        a["fine"] += float(e.get("late_fee_applied") or 0)
        a["paid"] += float(e.get("amount_paid") or 0)
        if e.get("status") in _OPEN:
            a["balance"] += float(e.get("remaining_balance") if e.get("remaining_balance") is not None
                                  else float(e.get("net_amount") or 0) - float(e.get("amount_paid") or 0))
            d = e.get("due_date")
            if d and (a["oldest_due"] is None or d < a["oldest_due"]):
                a["oldest_due"] = d
    rows = []
    for a in agg.values():
        for k in ("gross", "discount", "fine", "paid", "balance"):
            a[k] = round(a[k], 2)
        if balance != "all" and a["balance"] <= 0.004:
            continue
        rows.append(a)
    rows.sort(key=lambda r: (r["class_section"], r["student_name"]))
    return rows


# ── Balance Fees Report With Remark ───────────────────────────────────────────────────────────────

async def _latest_remarks(student_ids: list) -> dict:
    """Most recent remark per student. A remark saved empty clears the earlier one (history is kept)."""
    docs = await F.db.fee_remarks.find({"student_id": {"$in": student_ids}}, {"_id": 0}).sort("created_at", -1).to_list(100000)
    out: dict = {}
    for d in docs:
        out.setdefault(d["student_id"], d)
    return {k: v for k, v in out.items() if (v.get("remark") or "").strip()}


async def _balance_remark_rows(**kw) -> list:
    rows = await _balance_rows(**kw)
    if not rows:
        return rows
    remarks = await _latest_remarks([r["student_id"] for r in rows])
    for r in rows:
        d = remarks.get(r["student_id"]) or {}
        r["remark"] = d.get("remark", "")
        r["remark_by"] = d.get("created_by_name", "")
        r["remark_on"] = str(d.get("created_at", ""))[:10]
    return rows


@F.router.post("/fees/remarks")
async def save_fee_remark(request: F.Request):
    """Add a note to a student's dues (shown in the Balance Fees Report With Remark). Each save is kept as history;
    saving an empty note clears the current one. A note is not a financial record and changes no amount."""
    user = await F.require_roles(F.UserRole.ADMIN, F.UserRole.ACCOUNTANT)(request)
    body = await request.json()
    student_id = body.get("student_id")
    remark = (body.get("remark") or "").strip()
    if len(remark) > 500:
        raise HTTPException(status_code=400, detail="Keep the remark under 500 characters.")
    if not student_id or not await F.db.students.find_one({"student_id": student_id}, {"_id": 1}):
        raise HTTPException(status_code=404, detail="Student not found")
    doc = {"remark_id": f"rmk_{F.uuid.uuid4().hex[:12]}", "student_id": student_id, "remark": remark,
           "created_by": user.get("user_id"), "created_by_name": user.get("name") or user.get("email") or "",
           "created_at": F.datetime.now(F.timezone.utc).isoformat()}
    await F.db.fee_remarks.insert_one(dict(doc))
    await F.create_audit_log("fee_remark", doc["remark_id"], "create" if remark else "clear",
                             {"student_id": student_id, "remark": remark}, user)
    return {"message": "Remark saved." if remark else "Remark cleared.", "remark": remark}


# ── Statements (one student) ──────────────────────────────────────────────────────────────────────

async def _student_for_statement(student_id: Optional[str]) -> dict:
    if not student_id:
        raise HTTPException(status_code=400, detail="Choose a student for this statement.")
    s = await F.db.students.find_one({"student_id": student_id}, {**F._REPORT_STUDENT_FIELDS, "is_active": 1})
    if not s:
        raise HTTPException(status_code=404, detail="Student not found")
    return s


async def _statement_rows(student_id=None, academic_year=None, as_of_date=None, **_i) -> list:
    """Fees Statement: a running account for one student.

    Debit = a fee charged (on its due date) or a fine; Credit = a discount, a waived fine or a payment received.
    The closing balance equals what the Due / Balance reports show for the student."""
    s = await _student_for_statement(student_id)
    q: dict = {"student_id": student_id, "status": {"$ne": "waived"}}
    if academic_year:
        q["academic_year"] = academic_year
    if as_of_date:
        q["due_date"] = {"$lte": as_of_date}
    entries = await F.db.student_ledger.find(q, {"_id": 0}).to_list(5000)
    entries.sort(key=lambda e: (e.get("due_date") or "", str(e.get("created_at") or "")))   # same-day fees in the order they were created
    events = []   # (date, order, particulars, reference, debit, credit)
    paid_by_entries = 0.0
    pay_ids = set()
    for idx, e in enumerate(entries):
        due = e.get("due_date") or ""
        name = (e.get("description") or F._category_label(e)).replace(" (seeded due)", "")
        gross = float(e.get("gross_amount") or 0)
        events.append((due, 0 + idx / 1000.0, name, "", gross, 0.0))
        disc = float(e.get("concession_amount") or 0)
        if disc > 0:
            events.append((due, 1 + idx / 1000.0, f"Discount: {e.get('concession_reason') or 'Concession'}", "", 0.0, disc))
        fine_gross = float(e.get("fine_accrued") if e.get("fine_accrued") is not None else e.get("late_fee_applied") or 0)
        if fine_gross > 0:
            events.append((due, 2 + idx / 1000.0, f"Fine — {name}", "", fine_gross, 0.0))
        waived = float(e.get("fine_waived") or 0)
        if waived > 0:
            events.append((due, 3 + idx / 1000.0, f"Fine waived — {name}", "", 0.0, waived))
        paid_by_entries += float(e.get("amount_paid") or 0)
        for a in e.get("payment_allocations") or []:
            if a.get("payment_id"):
                pay_ids.add(a["payment_id"])
    pq = {"student_id": student_id}
    if academic_year:
        pq["academic_year"] = academic_year
    payments = await F.db.fee_payments.find(pq, {"_id": 0}).sort("payment_date", 1).to_list(5000)
    shown_paid = 0.0
    for p in payments:
        if as_of_date and str(p.get("payment_date", ""))[:10] > as_of_date:
            continue
        # Only the part of the payment that settled the fees listed above (a payment can also cover other sessions).
        share = sum(F._collected_by_payment(e, p.get("payment_id"))
                    for e in entries if e["ledger_id"] in (p.get("installment_ids") or []))
        if share <= 0:
            continue
        shown_paid += share
        events.append((str(p.get("payment_date", ""))[:10], 4, f"Payment — {F._payment_mode_text(p)}",
                       p.get("receipt_number", ""), 0.0, round(share, 2)))
    gap = round(paid_by_entries - shown_paid, 2)
    if abs(gap) > 0.004:
        # Paid amounts on the fees that no receipt explains (older or imported records): shown, never hidden.
        events.append(("", 5, "Payments recorded on fees (no matching receipt)", "", 0.0 if gap > 0 else -gap, gap if gap > 0 else 0.0))
    events.sort(key=lambda x: (x[0] or "9999", x[1]))
    rows, bal = [], 0.0
    for date, _o, part, ref, debit, credit in events:
        bal = round(bal + debit - credit, 2)
        rows.append({"date": date, "particulars": part, "reference": ref, "debit": round(debit, 2),
                     "credit": round(credit, 2), "balance": bal,
                     "admission_number": s.get("admission_number", ""),
                     "student_name": f"{s.get('first_name', '')} {s.get('last_name', '')}".strip(),
                     "class_section": F._rpt_class_section(s)})
    return rows


async def _balance_statement_rows(student_id=None, academic_year=None, as_of_date=None, **_i) -> list:
    """Balance Fees Statement: only the fees still owed by one student, oldest first."""
    s = await _student_for_statement(student_id)
    q: dict = {"student_id": student_id, "status": {"$in": _OPEN}}
    if academic_year:
        q["academic_year"] = academic_year
    if as_of_date:
        q["due_date"] = {"$lte": as_of_date}
    entries = await F.db.student_ledger.find(q, {"_id": 0}).sort("due_date", 1).to_list(5000)
    rows = []
    for e in entries:
        net = float(e.get("net_amount") or 0)
        paid = float(e.get("amount_paid") or 0)
        rows.append({
            "fee": (e.get("description") or F._category_label(e)).replace(" (seeded due)", ""),
            "due_date": e.get("due_date"),
            "status": (e.get("status") or "").replace("_", " ").title(),
            "gross": round(float(e.get("gross_amount") or 0), 2),
            "discount": round(float(e.get("concession_amount") or 0), 2),
            "fine": round(float(e.get("late_fee_applied") or 0), 2),
            "net": round(net, 2),
            "paid": round(paid, 2),
            "balance": round(float(e.get("remaining_balance") if e.get("remaining_balance") is not None else net - paid), 2),
            "admission_number": s.get("admission_number", ""),
            "student_name": f"{s.get('first_name', '')} {s.get('last_name', '')}".strip(),
            "class_section": F._rpt_class_section(s),
        })
    return rows


# ── Payroll Report ────────────────────────────────────────────────────────────────────────────────

async def _payroll_rows(duration="this_month", start_date=None, end_date=None, status=None, designation=None, **_i) -> list:
    """One row per employee per month, from the frozen payroll records (gross, deductions, net, paid status)."""
    q: dict = {}
    if duration and duration != "all_time":
        rs, re_ = F._duration_range(duration, start_date, end_date)
        q["month_year"] = {"$gte": rs[:7], "$lte": re_[:7]}
    if status:
        q["status"] = status
    recs = await F.db.payroll.find(q, {"_id": 0}).sort([("month_year", 1), ("employee_id", 1)]).to_list(50000)
    if not recs:
        return []
    emps = await F.db.employees.find({"employee_id": {"$in": list({r["employee_id"] for r in recs})}},
                                     {"_id": 0, "employee_id": 1, "first_name": 1, "last_name": 1, "designation": 1,
                                      "department": 1}).to_list(50000)
    emap = {e["employee_id"]: e for e in emps}
    rows = []
    for r in recs:
        e = emap.get(r["employee_id"], {})
        if designation and (e.get("designation") or "").strip().lower() != designation.strip().lower():
            continue
        rows.append({
            "month": r.get("month_year", ""),
            "employee_id": r["employee_id"],
            "employee_name": f"{e.get('first_name', '')} {e.get('last_name', '')}".strip() or r["employee_id"],
            "designation": e.get("designation", "") or "",
            "gross": round(float(r.get("gross_salary") or 0), 2),
            "lwp": round(float(r.get("lwp_deduction") or 0), 2),
            "pf": round(float(r.get("pf_deduction") or 0), 2),
            "esi": round(float(r.get("esi_deduction") or 0), 2),
            "tds": round(float(r.get("tds_deduction") or 0), 2),
            "other": round(float(r.get("other_deductions") or 0), 2),
            "deductions": round(float(r.get("total_deductions") or 0), 2),
            "net": round(float(r.get("net_salary") or 0), 2),
            "status": str(r.get("status") or "").replace("_", " ").title(),
            "paid_on": str(r.get("paid_at") or "")[:10],
            "reference": r.get("payment_reference") or "",
        })
    return rows


# ── Income reports ──────────────────────────────────────────────────────────────────────
# Income  = income entries + every fee payment received (group "Fees", one row per day)
# Cancelled entries never count unless the report is asked for them (status=cancelled / all).

async def _entry_rows(kind: str, duration, start_date, end_date, academic_year, category, status) -> list:
    status = (status or "active").lower()
    rs = re_ = None
    if duration and duration != "all_time":
        rs, re_ = F._duration_range(duration, start_date, end_date)
    auto_group = "Fees"
    q: dict = {"kind": kind}
    if status in ("active", "cancelled"):
        q["status"] = status
    if rs:
        q["date"] = {"$gte": rs, "$lte": re_}
    if academic_year:
        q["academic_year"] = academic_year
    if category and category not in ("all",):
        q["group_name"] = {"$regex": f"^{F.re.escape(category)}$", "$options": "i"}
    rows = []
    for e in await F.db.finance_entries.find(q, {"_id": 0}).to_list(50000):
        rows.append({"date": e["date"], "group": e["group_name"], "description": e.get("remark") or "", "party": e.get("party") or "",
                     "payment_mode": F._payment_mode_label(e.get("payment_mode")), "reference": e.get("reference") or "", "amount": e["amount"],
                     "status": e["status"].title(), "source": "manual", "entry_id": e["entry_id"], "entered_by": e.get("created_by_name") or ""})
    if status in ("active", "all") and (not category or category.lower() == auto_group.lower()):
        if kind == "income":
            pq = F._payment_date_query(duration if rs else "all_time", start_date, end_date)
            if academic_year:
                pq["academic_year"] = academic_year
            per_day: dict = {}
            for p in await F.db.fee_payments.find(pq, {"_id": 0, "payment_date": 1, "amount": 1}).to_list(200000):
                d = str(p.get("payment_date", ""))[:10]
                a = per_day.setdefault(d, [0.0, 0])
                a[0] += float(p.get("amount") or 0)
                a[1] += 1
            for d, (amt, n) in per_day.items():
                rows.append({"date": d, "group": "Fees", "description": f"Fee collections ({n} receipt{'s' if n != 1 else ''})", "party": "Students / parents",
                             "payment_mode": "Various", "reference": "", "amount": round(amt, 2), "status": "Active", "source": "fees", "entry_id": "", "entered_by": ""})
    rows.sort(key=lambda r: (r["date"], r["group"]), reverse=True)
    return rows


async def _income_rows(duration="all_time", start_date=None, end_date=None, academic_year=None, category=None, status=None, **_i):
    return await _entry_rows("income", duration, start_date, end_date, academic_year, category, status)


def _by_group(rows: list) -> list:
    agg: dict = {}
    for r in rows:
        a = agg.setdefault(r["group"], [0, 0.0])
        a[0] += 1
        a[1] += r["amount"]
    total = sum(v[1] for v in agg.values()) or 1.0
    return [{"group": g, "entries": n, "amount": round(a, 2), "share": f"{a / total * 100:.1f}%"} for g, (n, a) in sorted(agg.items(), key=lambda kv: -kv[1][1])]


async def _income_group_rows(**kw):
    return _by_group(await _income_rows(**kw))


# ── Due Fees Report and Payment Report (one line per fee) ─────────────────────────────────────────

def _fee_line_label(e: dict) -> str:
    """The fee head, with the month for a monthly fee: 'Tuition + E-Learning Fee (Jan 2027)'."""
    label = F._category_label(e)
    if e.get("fee_type") == "monthly" and e.get("due_date"):
        try:
            label += " (" + F.datetime.strptime(str(e["due_date"])[:10], "%Y-%m-%d").strftime("%b %Y") + ")"
        except ValueError:
            pass
    return label


def _money(v) -> float:
    try:
        return round(float(v or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _ledger_filter(fee_component, fee_month, e: dict) -> bool:
    if fee_component:
        ok = {fee_component} | ({"e_learning"} if fee_component == "tuition" else set())
        if e.get("fee_component") not in ok:
            return False
    if fee_month and (e.get("due_date") or "")[5:7] != fee_month:
        return False
    return True


def _with_subtotals(rows: list, group_by, key_fns: dict, label_fns: dict, fields: list, sum_fields: list, label_field: str) -> list:
    """Order the rows by the chosen grouping and add a 'Total - <group>' line after each group and a grand total at the end.
    With no grouping (or an unknown one) the rows are returned unchanged."""
    kf = key_fns.get(group_by or "")
    if not kf:
        return rows
    rows = sorted(rows, key=lambda r: str(kf(r)).lower())     # stable: the existing order is kept inside a group
    out, cur, acc, grand = [], object(), None, {f: 0.0 for f in sum_fields}

    def total_row(name, sums):
        t = {f: "" for f in fields}
        t.update({f: round(sums[f], 2) for f in sum_fields})
        t[label_field] = name
        t["is_subtotal"] = True
        return t

    for r in rows:
        k = kf(r)
        if k != cur:
            if acc is not None:
                out.append(total_row(f"Total — {label_fns[group_by](cur)}", acc))
            cur, acc = k, {f: 0.0 for f in sum_fields}
        for f in sum_fields:
            acc[f] += r.get(f) or 0
            grand[f] += r.get(f) or 0
        out.append(r)
    if acc is not None:
        out.append(total_row(f"Total — {label_fns[group_by](cur)}", acc))
        out.append(total_row("Grand total", grand))
    return out


async def _students_by_id(student_ids) -> dict:
    fields = dict(F._REPORT_STUDENT_FIELDS)
    fields.update({"is_active": 1})
    sts = await F.db.students.find({"student_id": {"$in": list(student_ids)}}, fields).to_list(100000) if student_ids else []
    return {s["student_id"]: s for s in sts}


async def _user_names(ids) -> dict:
    return await F._collector_display_names(ids)


DUE_FIELDS = ["admission_number", "student_name", "class_section", "fee_type", "total_fee", "paid", "discount", "fine", "balance"]


async def _due_fees_rows(duration="all_time", start_date=None, end_date=None, class_name=None, section=None, fee_component=None,
                         fee_month=None, academic_year=None, collected_by=None, group_by=None, student_id=None,
                         student_status="active", **_i) -> list:
    """One line per fee that still has a balance: what the fee is, what is paid, the discount and fine on it, what is left.
    Balance = fee - discount + fine - paid, so a part-paid fee shows only what remains. `duration` narrows by DUE DATE."""
    q: dict = {"status": {"$in": ["pending", "overdue", "partially_paid"]}}
    if academic_year:
        q["academic_year"] = academic_year
    if duration and duration != "all_time":
        rs, re_ = F._duration_range(duration, start_date, end_date)
        q["due_date"] = {"$gte": rs, "$lte": re_}
    if student_id:
        q["student_id"] = student_id
    entries = [e for e in await F.db.student_ledger.find(q, {"_id": 0}).to_list(200000) if _ledger_filter(fee_component, fee_month, e)]
    smap = await _students_by_id({e["student_id"] for e in entries})
    status = (student_status or "active").lower()

    collectors = {}
    wanted_collectors = {x.strip() for x in str(collected_by or "").split(",") if x.strip()}
    if collected_by:
        pids = {a.get("payment_id") for e in entries for a in (e.get("payment_allocations") or [])} | {e.get("payment_id") for e in entries}
        pays = await F.db.fee_payments.find({"payment_id": {"$in": [p for p in pids if p]}}, {"_id": 0, "payment_id": 1, "collected_by": 1}).to_list(200000)
        collectors = {p["payment_id"]: p.get("collected_by") for p in pays}

    rows = []
    for e in entries:
        s = smap.get(e["student_id"])
        if not s or not F._rpt_student_ok(s, class_name, section):
            continue
        if status == "active" and not s.get("is_active", True):
            continue
        if status == "inactive" and s.get("is_active", True):
            continue
        gross, disc, fine, paid = _money(e.get("gross_amount")), _money(e.get("concession_amount")), _money(e.get("late_fee_applied")), _money(e.get("amount_paid"))
        net = _money(e.get("net_amount")) if e.get("net_amount") is not None else round(gross - disc + fine, 2)
        bal = round(net - paid, 2)
        if bal <= 0.005:
            continue
        if collected_by:
            if paid <= 0.005:
                continue                                   # nothing collected on it yet, so nobody collected it
            ids = [a.get("payment_id") for a in (e.get("payment_allocations") or [])] or [e.get("payment_id")]
            if not any(collectors.get(i) in wanted_collectors for i in ids):
                continue
        rows.append({
            "admission_number": s.get("admission_number", ""), "student_name": f"{s.get('first_name', '')} {s.get('last_name', '')}".strip(),
            "class_section": F._rpt_class_section(s), "fee_type": _fee_line_label(e),
            "total_fee": gross, "paid": paid, "discount": disc, "fine": fine, "balance": bal,
            "_class": s.get("class_name") or "", "_fee": F._category_label(e), "_due": str(e.get("due_date") or "")[:10],
        })
    rows.sort(key=lambda r: (r["class_section"], r["student_name"], r["_due"]))
    return _with_subtotals(
        rows, group_by,
        {"class": lambda r: r["_class"] + "|" + r["class_section"], "fee_type": lambda r: r["_fee"], "student": lambda r: r["student_name"] + "|" + r["admission_number"]},
        {"class": lambda k: k.split("|")[1] or "No class", "fee_type": lambda k: k, "student": lambda k: k.split("|")[0]},
        DUE_FIELDS, ["total_fee", "paid", "discount", "fine", "balance"], "student_name")


PAY_FIELDS = ["payment_id", "date", "admission_number", "student_name", "class_section", "fee_type", "collect_by", "payment_mode",
              "paid_amount", "discount", "fine", "total"]


async def _payment_rows(duration="all_time", start_date=None, end_date=None, class_name=None, section=None, fee_component=None,
                        fee_month=None, academic_year=None, collected_by=None, group_by=None, payment_status="all",
                        payment_method=None, student_id=None, **_i) -> list:
    """Paid lines (one per fee a payment covered) and/or Unpaid lines (one per fee still owing), chosen by `payment_status`.

    A paid line is what THAT payment put towards that fee; a fee paid in instalments has a line for each. A payment that was
    reversed, in whole or for one fee, no longer counts (the fee goes back to Unpaid). Discount and Fine on a line are that
    line's share of the fee's discount and fine, so totals never count them twice. Total = Paid + Discount - Fine: the fee (before
    discount and fine) that the line settles."""
    want = (payment_status or "all").lower()
    rows = []

    def share(e, amount):
        net = _money(e.get("net_amount")) or 0.0
        p = min(1.0, amount / net) if net > 0 else 1.0
        return round(_money(e.get("concession_amount")) * p, 2), round(_money(e.get("late_fee_applied")) * p, 2)

    if want in ("paid", "all"):
        pq = F._payment_date_query(duration or "all_time", start_date, end_date)
        if academic_year:
            pq["academic_year"] = academic_year
        if payment_method:
            pq["payment_method"] = F._payment_method_filter(payment_method)
        if F._collector_filter(collected_by) is not None:
            pq["collected_by"] = F._collector_filter(collected_by)
        if student_id:
            pq["student_id"] = student_id
        pq["reversal_of"] = None                      # the original receipts; a reversal is not a payment
        payments = [p for p in await F.db.fee_payments.find(pq, {"_id": 0}).to_list(200000) if _money(p.get("amount")) > 0]
        lids = list({i for p in payments for i in (p.get("installment_ids") or []) if i})
        entries = {e["ledger_id"]: e for e in (await F.db.student_ledger.find({"ledger_id": {"$in": lids}}, {"_id": 0}).to_list(200000) if lids else [])}
        smap = await _students_by_id({p["student_id"] for p in payments})
        names = await _user_names([p.get("collected_by") for p in payments])
        for p in payments:
            s = smap.get(p["student_id"]) or {}
            if not F._rpt_student_ok(s, class_name, section):
                continue
            base = {"payment_id": p.get("receipt_number", ""), "date": str(p.get("payment_date", ""))[:10],
                    "admission_number": s.get("admission_number", ""), "student_name": f"{s.get('first_name', '')} {s.get('last_name', '')}".strip(),
                    "class_section": F._rpt_class_section(s), "collect_by": names.get(p.get("collected_by"), p.get("collected_by") or ""),
                    "payment_mode": F._payment_mode_text(p), "_mode": F._payment_mode_label(p.get("payment_method")),
                    "_class": s.get("class_name") or "", "status": "Paid"}
            reversed_ids = set(p.get("reversed_ledger_ids") or [])
            linked = [entries[i] for i in (p.get("installment_ids") or []) if i in entries]
            if not linked:
                if not (fee_component or fee_month):
                    rows.append({**base, "fee_type": "Fees", "_fee": "Fees", "paid_amount": _money(p.get("amount")), "discount": 0.0, "fine": 0.0,
                                 "total": _money(p.get("amount"))})
                continue
            for e in linked:
                if e["ledger_id"] in reversed_ids or not _ledger_filter(fee_component, fee_month, e):
                    continue
                allocs = e.get("payment_allocations") or []
                if allocs:
                    amt = round(sum(_money(a.get("amount")) for a in allocs if a.get("payment_id") == p["payment_id"]), 2)
                else:                                   # fees paid before allocations were recorded
                    amt = _money(e.get("net_amount")) if (e.get("status") == "paid" and e.get("payment_id") == p["payment_id"]) else 0.0
                if amt <= 0.005:
                    continue
                d, f = share(e, amt)
                rows.append({**base, "fee_type": _fee_line_label(e), "_fee": F._category_label(e), "paid_amount": amt, "discount": d, "fine": f,
                             "total": round(amt + d - f, 2)})

    if want in ("unpaid", "all") and not collected_by and not payment_method:
        q: dict = {"status": {"$in": ["pending", "overdue", "partially_paid"]}}
        if academic_year:
            q["academic_year"] = academic_year
        if duration and duration != "all_time":
            rs, re_ = F._duration_range(duration, start_date, end_date)
            q["due_date"] = {"$gte": rs, "$lte": re_}
        if student_id:
            q["student_id"] = student_id
        owing = [e for e in await F.db.student_ledger.find(q, {"_id": 0}).to_list(200000) if _ledger_filter(fee_component, fee_month, e)]
        smap = await _students_by_id({e["student_id"] for e in owing})
        for e in owing:
            s = smap.get(e["student_id"]) or {}
            if not s.get("is_active", True) or not F._rpt_student_ok(s, class_name, section):
                continue
            gross, disc, fine = _money(e.get("gross_amount")), _money(e.get("concession_amount")), _money(e.get("late_fee_applied"))
            net = _money(e.get("net_amount")) if e.get("net_amount") is not None else round(gross - disc + fine, 2)
            bal = round(net - _money(e.get("amount_paid")), 2)
            if bal <= 0.005:
                continue
            d, f = share(e, bal)
            rows.append({"payment_id": "UNPAID", "date": str(e.get("due_date") or "")[:10], "admission_number": s.get("admission_number", ""),
                         "student_name": f"{s.get('first_name', '')} {s.get('last_name', '')}".strip(), "class_section": F._rpt_class_section(s),
                         "fee_type": _fee_line_label(e), "collect_by": "—", "payment_mode": "—", "paid_amount": 0.0, "discount": d, "fine": f,
                         "total": round(bal + d - f, 2), "_mode": "—", "_class": s.get("class_name") or "", "_fee": F._category_label(e),
                         "status": "Unpaid", "balance": bal})

    rows.sort(key=lambda r: (r["date"], r["payment_id"]), reverse=True)
    return _with_subtotals(
        rows, group_by,
        {"date": lambda r: r["date"], "class": lambda r: r["_class"] + "|" + r["class_section"], "fee_type": lambda r: r["_fee"],
         "collected_by": lambda r: r["collect_by"], "payment_mode": lambda r: r["_mode"], "student": lambda r: r["student_name"] + "|" + r["admission_number"]},
        {"date": lambda k: k or "No date", "class": lambda k: k.split("|")[1] or "No class", "fee_type": lambda k: k,
         "collected_by": lambda k: k or "—", "payment_mode": lambda k: k, "student": lambda k: k.split("|")[0]},
        PAY_FIELDS, ["paid_amount", "discount", "fine", "total"], "student_name")


@F.router.get("/fees/reports/collectors")
async def report_collectors(request: F.Request):
    """The people who have collected fees (for the Collect By filter)."""
    await F.require_roles(F.UserRole.ADMIN, F.UserRole.ACCOUNTANT)(request)
    # everyone who can collect fees (admins and accountants, by name) plus anyone who has collected a payment before
    staff = await F.db.users.find({"role": {"$in": ["admin", "accountant"]}}, {"_id": 0, "user_id": 1}).to_list(10000)
    ids = list({*(i for i in await F.db.fee_payments.distinct("collected_by") if i), *(u["user_id"] for u in staff)})
    names = await _user_names(ids)
    roles = {u["user_id"]: u.get("role") for u in await F.db.users.find({"user_id": {"$in": ids}}, {"_id": 0, "user_id": 1, "role": 1}).to_list(10000)}
    return sorted(({"user_id": i, "name": names.get(i, i), "role": roles.get(i) or ""} for i in ids), key=lambda x: x["name"].lower())


# ── Columns + routes ──────────────────────────────────────────────────────────────────────────────

_S, _D, _I, _N = F._fmt_str, F._fmt_date, F._fmt_inr, _fmt_inr_nt

COLLECTION_COLUMNS = [
    ("Date", "payment_date", _D, "C"), ("Receipt No", "receipt_number", _S, "L"),
    ("Admission No", "admission_number", _S, "L"), ("Student Name", "student_name", _S, "L"),
    ("Class (Section)", "class_section", _S, "L"), ("Fee Heads", "fee_heads", _S, "L"),
    ("Mode", "payment_mode", _S, "L"), ("Transaction ID", "transaction_id", _S, "L"),
    ("Amount (Rs.)", "amount", _I, "R"),
]
DAILY_COLUMNS = [
    ("Receipt No", "receipt_number", _S, "L"), ("Date", "payment_date", _D, "C"),
    ("Admission No", "admission_number", _S, "L"), ("Student Name", "student_name", _S, "L"),
    ("Class (Section)", "class_section", _S, "L"), ("Fee Heads", "fee_heads", _S, "L"),
    ("Mode", "payment_mode", _S, "L"), ("Collected By", "collected_by", _S, "L"),
    ("Amount (Rs.)", "amount", _I, "R"),
]
BALANCE_COLUMNS = [
    ("Admission No", "admission_number", _S, "L"), ("Student Name", "student_name", _S, "L"),
    ("Mobile", "mobile", _S, "L"), ("Class (Section)", "class_section", _S, "L"),
    ("Status", "student_status", _S, "C"), ("Fees (Rs.)", "gross", _I, "R"),
    ("Discount (Rs.)", "discount", _I, "R"), ("Fine (Rs.)", "fine", _I, "R"),
    ("Paid (Rs.)", "paid", _I, "R"), ("Balance (Rs.)", "balance", _I, "R"),
]
BALANCE_REMARK_COLUMNS = BALANCE_COLUMNS[:-1] + [
    ("Balance (Rs.)", "balance", _I, "R"), ("Remark", "remark", _S, "L"), ("Remark By", "remark_by", _S, "L"),
    ("Remark On", "remark_on", _D, "C"),
]
STATEMENT_COLUMNS = [
    ("Date", "date", _D, "C"), ("Particulars", "particulars", _S, "L"), ("Receipt No", "reference", _S, "L"),
    ("Debit (Rs.)", "debit", _I, "R"), ("Credit (Rs.)", "credit", _I, "R"), ("Balance (Rs.)", "balance", _N, "R"),
]
BALANCE_STATEMENT_COLUMNS = [
    ("Fee", "fee", _S, "L"), ("Due Date", "due_date", _D, "C"), ("Status", "status", _S, "C"),
    ("Fees (Rs.)", "gross", _I, "R"), ("Discount (Rs.)", "discount", _I, "R"), ("Fine (Rs.)", "fine", _I, "R"),
    ("Paid (Rs.)", "paid", _I, "R"), ("Balance (Rs.)", "balance", _I, "R"),
]
ENTRY_COLUMNS = [
    ("Date", "date", _D, "C"), ("Group", "group", _S, "L"), ("Description", "description", _S, "L"), ("Party", "party", _S, "L"),
    ("Mode", "payment_mode", _S, "L"), ("Reference", "reference", _S, "L"), ("Amount (Rs.)", "amount", _I, "R"), ("Status", "status", _S, "C"),
]
GROUP_COLUMNS = [("Group", "group", _S, "L"), ("Entries", "entries", _S, "C"), ("Amount (Rs.)", "amount", _I, "R"), ("Share", "share", _S, "C")]
DUE_FEE_COLUMNS = [
    ("Admission No.", "admission_number", _S, "L"), ("Student Name", "student_name", _S, "L"), ("Class", "class_section", _S, "L"),
    ("Fee Type", "fee_type", _S, "L"), ("Total Fee (Rs.)", "total_fee", _I, "R"), ("Paid Amount (Rs.)", "paid", _I, "R"),
    ("Discount (Rs.)", "discount", _I, "R"), ("Fine (Rs.)", "fine", _I, "R"), ("Balance Due (Rs.)", "balance", _I, "R"),
]
PAYMENT_COLUMNS = [
    ("Payment ID", "payment_id", _S, "L"), ("Date", "date", _D, "C"), ("Admission No.", "admission_number", _S, "L"),
    ("Student Name", "student_name", _S, "L"), ("Class", "class_section", _S, "L"), ("Fee Type", "fee_type", _S, "L"),
    ("Collect By", "collect_by", _S, "L"), ("Payment Mode", "payment_mode", _S, "L"), ("Paid Amount (Rs.)", "paid_amount", _I, "R"),
    ("Discount (Rs.)", "discount", _I, "R"), ("Fine (Rs.)", "fine", _I, "R"), ("Total (Rs.)", "total", _I, "R"),
]
UNPAID_ADMISSION_COLUMNS = [
    ("Admission Date", "admission_date", _D, "C"), ("Admission No.", "admission_number", _S, "L"), ("Student Name", "student_name", _S, "L"),
    ("Class", "class_section", _S, "L"), ("Parent Mobile", "mobile", _S, "L"), ("Payment Status", "payment_status", _S, "C"),
    ("Outstanding (Rs.)", "outstanding", _I, "R"), ("Attempts", "attempts", _S, "C"), ("Reason", "reason", _S, "L"), ("Admitted By", "admitted_by", _S, "L"),
]
PAYROLL_COLUMNS = [
    ("Month", "month", _S, "C"), ("Employee", "employee_name", _S, "L"), ("Designation", "designation", _S, "L"),
    ("Gross (Rs.)", "gross", _I, "R"), ("LWP (Rs.)", "lwp", _I, "R"), ("PF (Rs.)", "pf", _I, "R"),
    ("ESI (Rs.)", "esi", _I, "R"), ("TDS (Rs.)", "tds", _I, "R"), ("Other (Rs.)", "other", _I, "R"),
    ("Net Pay (Rs.)", "net", _I, "R"), ("Status", "status", _S, "C"), ("Paid On", "paid_on", _D, "C"),
]


async def _unpaid_admission_rows(duration="all_time", start_date=None, end_date=None, class_name=None, section=None,
                                 academic_year=None, student_id=None, student_status="active", **_i) -> list:
    """Completed admissions whose admission-time fees (registration, admission, caution deposit, annual, ...) are still owing, so
    admissions where the payment failed - or was never recorded - can be found and collected. Worked out from the fee ledger itself
    (the same records as the Fees page and the Due Fees Report), so it is never out of step with them. `duration` is the admission date."""
    q: dict = {"status": "completed", "student_id": {"$ne": None}}
    if student_id:
        q["student_id"] = student_id
    apps = await F.db.onboarding.find(q, {"_id": 0}).to_list(200000)
    apps = [a for a in apps if not a.get("admission_fee_paid") or a.get("admission_payment_status") == "failed"]
    if not apps:
        return []
    sids = {a["student_id"] for a in apps}
    # (the shared lookup does not carry the session, admission date or phone, which this report filters on and shows)
    fields = {**F._REPORT_STUDENT_FIELDS, "is_active": 1, "academic_year": 1, "admission_date": 1, "parent_phone": 1, "phone": 1}
    smap = {x["student_id"]: x for x in await F.db.students.find({"student_id": {"$in": list(sids)}}, fields).to_list(100000)}
    owing: dict = {}
    for e in await F.db.student_ledger.find({"student_id": {"$in": list(sids)}, "fee_type": {"$in": ["one_time", "yearly"]},
                                             "status": {"$in": ["pending", "overdue", "partially_paid"]}}, {"_id": 0}).to_list(500000):
        net = _money(e.get("net_amount")) if e.get("net_amount") is not None else round(_money(e.get("gross_amount")) - _money(e.get("concession_amount")), 2)
        bal = round(net - _money(e.get("amount_paid")), 2)
        if bal > 0.005:
            owing[e["student_id"]] = round(owing.get(e["student_id"], 0) + bal, 2)
    paid_any = {p["student_id"] for p in await F.db.fee_payments.find(
        {"student_id": {"$in": list(sids)}, "reversal_of": {"$exists": False}}, {"_id": 0, "student_id": 1}).to_list(500000)}
    names = await F._collector_display_names([a.get("created_by") for a in apps])
    rs = re_ = None
    if duration and duration != "all_time":
        rs, re_ = F._duration_range(duration, start_date, end_date)
    status = (student_status or "active").lower()
    rows = []
    for a in apps:
        s = smap.get(a["student_id"])
        if not s or a["student_id"] not in owing or not F._rpt_student_ok(s, class_name, section):
            continue
        if academic_year and s.get("academic_year") != academic_year:
            continue
        if status == "active" and not s.get("is_active", True):
            continue
        if status == "inactive" and s.get("is_active", True):
            continue
        adm_date = str(s.get("admission_date") or a.get("completed_at") or "")[:10]
        if rs and not (rs <= adm_date <= re_):
            continue
        if a.get("admission_payment_status") == "failed":
            label = "Payment Failed"
        elif a["student_id"] in paid_any:
            label = "Part Paid"
        else:
            label = "Payment Pending"
        rows.append({
            "admission_date": adm_date, "admission_number": s.get("admission_number", ""),
            "student_name": f"{s.get('first_name', '')} {s.get('last_name', '')}".strip(),
            "class_section": f"{s.get('class_name', '')} ({s['section']})" if s.get("section") else s.get("class_name", ""),
            "mobile": s.get("parent_phone") or s.get("phone") or "", "payment_status": label, "outstanding": owing[a["student_id"]],
            "attempts": str(a.get("admission_payment_attempts") or 0), "reason": a.get("admission_payment_error") or "",
            "admitted_by": names.get(a.get("created_by"), ""),
        })
    rows.sort(key=lambda r: (r["admission_date"], r["admission_number"]), reverse=True)
    return rows


@F.router.get("/fees/reports/payment-methods")
async def report_payment_methods(request: F.Request):
    """The payment methods a report can be filtered by: the methods configured in Settings -> Payment Methods, plus every
    method that actually appears on a recorded payment (card-machine modes such as pos_card, or a method that has since been
    switched off), so no payment is ever left without a filter option. 'pos_terminal' is a collect-dialog choice, not a stored
    value, so choosing it matches every card-machine payment (pos_card, pos_upi, pos_all ...)."""
    await F.require_roles(F.UserRole.ADMIN, F.UserRole.ACCOUNTANT)(request)
    from routes.settings import _get_payment_methods
    configured = await _get_payment_methods()
    used = [m for m in await F.db.fee_payments.distinct("payment_method") if m]
    out, seen = [], set()
    for m in configured:
        v = m.get("value")
        if not v or v in seen or (m.get("active") is False and v not in used and v != "pos_terminal"):
            continue
        seen.add(v)
        out.append({"value": v, "label": m.get("label") or F._payment_mode_label(v)})
    for v in sorted(used):
        if v not in seen and not (v.startswith("pos_") and "pos_terminal" in seen):   # covered by the single POS option
            seen.add(v)
            out.append({"value": v, "label": F._payment_mode_label(v)})
    return out


def _student_title(title: str, rows: list) -> str:
    """Put the student's name on a statement so a printed copy says whose it is."""
    if rows and rows[0].get("student_name"):
        r = rows[0]
        return f"{title} — {r['student_name']} ({r.get('admission_number', '')}), {r.get('class_section', '')}"
    return title


_registered = False


def register():
    global _registered
    if _registered:
        return
    _registered = True
    F._add_report_routes("online-collection", "Online Fees Collection Report", COLLECTION_COLUMNS, _online_rows, "online-collection")
    F._add_report_routes("online-admission-collection", "Online Admission Fees Collection Report", COLLECTION_COLUMNS,
                         _online_admission_rows, "online-admission-collection")
    F._add_report_routes("daily-collection", "Daily Collection Report", DAILY_COLUMNS, _daily_rows, "daily-collection")
    F._add_report_routes("balance", "Balance Fees Report", BALANCE_COLUMNS, _balance_rows, "balance-fees")
    F._add_report_routes("balance-remark", "Balance Fees Report With Remark", BALANCE_REMARK_COLUMNS,
                         _balance_remark_rows, "balance-fees-with-remark")
    F._add_report_routes("fees-statement", "Fees Statement", STATEMENT_COLUMNS, _statement_rows, "fees-statement",
                         title_fn=_student_title)
    F._add_report_routes("balance-statement", "Balance Fees Statement", BALANCE_STATEMENT_COLUMNS,
                         _balance_statement_rows, "balance-statement", title_fn=_student_title)
    F._add_report_routes("income", "Income Report", ENTRY_COLUMNS, _income_rows, "income-report")
    F._add_report_routes("income-group", "Income Group Report", GROUP_COLUMNS, _income_group_rows, "income-group-report")
    F._add_report_routes("due-fees", "Due Fees Report", DUE_FEE_COLUMNS, _due_fees_rows, "due-fees-report")
    F._add_report_routes("payment", "Payment Report", PAYMENT_COLUMNS, _payment_rows, "payment-report")
    F._add_report_routes("unpaid-admissions", "Unpaid Admission Payments", UNPAID_ADMISSION_COLUMNS, _unpaid_admission_rows, "unpaid-admission-payments")
    F._add_report_routes("payroll", "Payroll Report", PAYROLL_COLUMNS, _payroll_rows, "payroll-report")


register()   # runs once everything above is defined, whichever module is imported first
