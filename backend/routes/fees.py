"""
Shemford Futuristic School — Component-Based Fee Management System

Fee structure:
  One-time  : Registration, Admission, Caution Deposit
  Yearly    : Annual Charge, Activity Fee, Exam Fee, Lab Fee
  Monthly   : Tuition (12 months; 1st month collected at admission, rest month-by-month)

Admission flow:
  - Collect one-time + yearly + 1st month tuition → generate admission number → create ledger
  - Remaining 11 monthly tuition entries auto-generated after admission

Sibling discount:
  - 50% off admission fee
  - 15% off monthly tuition

Stream support (class 11/12):
  - Science, Arts, Commerce each have separate fee configs

Annual increase:
  - Admin can apply N% increase to all or selected classes for next session
"""
from pymongo.errors import DuplicateKeyError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from typing import Optional, List
from datetime import datetime, timezone, date, timedelta
import io
import logging
import re
import uuid
from pymongo import UpdateOne

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT

# ── Unicode font for Rs. symbol ──────────────────────────────────────────────────
import os as _os
from reportlab.pdfbase import pdfmetrics as _pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont as _TTFont

_PDF_FONT_REG  = "Helvetica"
_PDF_FONT_BOLD = "Helvetica-Bold"

for _reg, _bold in [
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/dejavu/DejaVuSans.ttf",
     "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
]:
    if _os.path.exists(_reg):
        try:
            _pdfmetrics.registerFont(_TTFont("_FeesSans", _reg))
            _pdfmetrics.registerFont(_TTFont("_FeesSans-Bold",
                                             _bold if _os.path.exists(_bold) else _reg))
            _PDF_FONT_REG  = "_FeesSans"
            _PDF_FONT_BOLD = "_FeesSans-Bold"
        except Exception:
            pass
        break


def _iso_to_dmy(s) -> str:
    """Convert YYYY-MM-DD to DD/MM/YYYY for PDF/report display."""
    if not s:
        return "—"
    s = str(s)
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return f"{s[8:10]}/{s[5:7]}/{s[0:4]}"
    return s


from database import db, client as mongo_client
from models import (
    UserRole, FeeComponentConfig, StudentLedgerEntry, FeePayment,
    FeeComponentType, FEE_COMPONENT_FREQUENCY
)
from auth_utils import get_current_user, require_roles, create_audit_log, request_session, enforce_session_scope, require_discount_access, can_give_discount
from fine_engine import accrue_fines, now_iso

router = APIRouter()
logger = logging.getLogger(__name__)

# Maps fee-config field names → canonical fee_component identifiers (FeeComponentType values)
CFG_FIELD_TO_COMPONENT = {
    "registration_fee": "registration",
    "admission_fee":    "admission",
    "caution_deposit":  "caution_deposit",
    "annual_charge":    "annual_charge",
    "activity_fee":     "activity_fee",
    "exam_fee":         "exam_fee",
    "lab_fee":          "lab_fee",
    "ai_robotics_fee":  "ai_robotics_fee",
    "monthly_tuition":  "tuition",
    "e_learning_fee":   "e_learning",
    "upgradation_fee":  "upgradation",
}

ACADEMIC_MONTHS = ["04", "05", "06", "07", "08", "09", "10", "11", "12", "01", "02", "03"]

# Human-readable labels for fee components — must match the report filter
# dropdown so the "Fees Type" column lines up with what admins can filter by.
_COMPONENT_LABELS = {
    "registration": "Registration Fee",
    "admission": "Admission Fee",
    "caution_deposit": "Caution Deposit",
    "annual_charge": "Annual Charge",
    "activity_fee": "Activity Fee",
    "exam_fee": "Exam Fee",
    "lab_fee": "Lab Fee",
    "ai_robotics_fee": "AI & Robotics Fee",
    "tuition": "Tuition Fee",
    "e_learning": "E-Learning Fee",
    "upgradation": "Upgradation Fee",
}


def _filter_label(fee_component: str = None, fee_month: str = None) -> str:
    """Human label for an active fee-type filter, matching the dropdown
    (e.g. fee_month='08' -> 'August Fees', fee_component='exam_fee' -> 'Exam Fee')."""
    import calendar
    if fee_month:
        try:
            return f"{calendar.month_name[int(fee_month)]} Fees"
        except (ValueError, IndexError):
            return "Tuition Fee"
    if fee_component:
        return _COMPONENT_LABELS.get(fee_component, fee_component.replace("_", " ").title())
    return ""


def _entry_category_label(e: dict) -> str:
    """Map a ledger entry to its display category, matching the report filter
    options: monthly tuition → '<Month> Fees', everything else → component label."""
    import calendar
    comp = e.get("fee_component")
    if comp == "tuition":
        dd = str(e.get("due_date") or "")
        try:
            mo = int(dd[5:7])
            return f"{calendar.month_name[mo]} Fees"
        except (ValueError, IndexError):
            return "Tuition Fee"
    if comp in _COMPONENT_LABELS:
        return _COMPONENT_LABELS[comp]
    if comp:
        return comp.replace("_", " ").title()
    return str(e.get("fee_type") or "")


def _report_category(e: dict) -> str:
    """Display category for a ledger entry in reports — tuition collapsed to a
    single 'Tuition Fee' (matches the Collection report and the filter dropdown)."""
    comp = e.get("fee_component")
    if comp and comp in _COMPONENT_LABELS:
        return _COMPONENT_LABELS[comp]
    if comp:
        return comp.replace("_", " ").title()
    return (e.get("fee_type") or "Other").replace("_", " ").title()

# ─── helpers ─────────────────────────────────────────────────────────────────

import re

def validate_academic_year(y: str):
    """Raise HTTPException if academic_year is not in YYYY-YYYY+1 format. (#14)"""
    if not re.match(r"^\d{4}-\d{4}$", y):
        raise HTTPException(status_code=400, detail="academic_year must be in YYYY-YYYY format (e.g. 2025-2026)")
    start, end = int(y[:4]), int(y[5:])
    if end != start + 1:
        raise HTTPException(status_code=400, detail="academic_year end year must be start year + 1 (e.g. 2025-2026)")


_FEE_AMOUNT_FIELDS = [
    "registration_fee", "admission_fee", "caution_deposit", "annual_charge",
    "activity_fee", "exam_fee", "lab_fee", "ai_robotics_fee",
    "monthly_tuition", "e_learning_fee", "upgradation_fee", "late_fee",
]


def validate_fee_amounts(body: dict):
    """Raise HTTPException if any fee field is negative. (#13)"""
    for field in _FEE_AMOUNT_FIELDS:
        if field in body:
            val = float(body[field])
            if val < 0:
                raise HTTPException(status_code=400, detail=f"{field} cannot be negative")


def ledger_entry_due(e: dict) -> float:
    """What is still owed on an unpaid or partly paid ledger entry (the rule /fees/pay uses):
    the remaining balance when one is recorded, otherwise net amount minus what has been paid."""
    rb = e.get("remaining_balance")
    if rb is not None and rb > 0:
        return round(float(rb), 2)
    return max(round(float(e.get("net_amount", 0) or 0) - float(e.get("amount_paid", 0) or 0), 2), 0.0)


def ledger_due_totals(entries: list) -> tuple:
    """(total_pending, total_overdue) over a student's ledger. A partly paid entry counts only for
    its remaining balance, whether its status is pending, overdue or partially_paid."""
    owing = ("pending", "overdue", "partially_paid")
    pending = round(sum(ledger_entry_due(e) for e in entries if e["status"] in owing), 2)
    overdue = round(sum(ledger_entry_due(e) for e in entries if e["status"] == "overdue"), 2)
    return pending, overdue


# Fee heads that fall due on the same date are listed in this order in the fee lists.
_LEDGER_LIST_FEE_ORDER = ["registration", "admission", "caution_deposit", "annual_charge", "activity_fee", "exam_fee",
                          "lab_fee", "ai_robotics_fee", "tuition", "e_learning", "upgradation"]
# Settled entries (nothing left to collect) sit at the bottom of the list.
_LEDGER_SETTLED_STATUSES = ("paid", "waived")


def ledger_list_order(entries) -> list:
    """Order one group of a student's fee list (one-time / yearly / monthly) for display.

    Unpaid fee heads come first and fully settled ones (paid, waived) last. "Unpaid" is every status with money
    still to collect: pending, overdue and partially_paid. Inside each section the entries run chronologically
    by due date (same-day fees in the fixed fee order above). Python's sort is stable, so equal keys keep their
    existing order.

    DISPLAY ONLY: a new list is returned and nothing is written back. Totals, payment allocation (which picks
    the oldest due first by its own query) and the payment history do not use this order.
    """
    def key(e):
        settled = 1 if e.get("status") in _LEDGER_SETTLED_STATUSES else 0
        comp = e.get("fee_component") or ""
        rank = _LEDGER_LIST_FEE_ORDER.index(comp) if comp in _LEDGER_LIST_FEE_ORDER else len(_LEDGER_LIST_FEE_ORDER)
        return (settled, str(e.get("due_date") or "9999-99-99")[:10], rank, str(e.get("month") or ""))

    return sorted(entries, key=key)


def get_academic_year_months(academic_year: str) -> List[str]:
    start_year = int(academic_year.split("-")[0])
    months = []
    for m in ACADEMIC_MONTHS:
        yr = start_year if int(m) >= 4 else start_year + 1
        months.append(f"{yr}-{m}")
    return months


def get_remaining_months(academic_year: str, from_date: str) -> List[str]:
    all_months = get_academic_year_months(academic_year)
    from_month = from_date[:7]
    return [m for m in all_months if m >= from_month]


def current_academic_year() -> str:
    now = datetime.now()
    if now.month >= 4:
        return f"{now.year}-{now.year + 1}"
    return f"{now.year - 1}-{now.year}"


async def active_session() -> str:
    """
    The school's active academic session. Reads the sessions collection
    (is_active=true) first, then the legacy school_settings doc, then the
    calendar-computed current year. New admissions / fees attach to THIS session.
    """
    try:
        sess = await db.sessions.find_one({"is_active": True}, {"_id": 0, "session_name": 1})
        if sess and sess.get("session_name"):
            return sess["session_name"]
    except Exception:
        pass
    try:
        doc = await db.school_settings.find_one({"_id": "session"}, {"_id": 0, "active_session": 1})
        if doc and doc.get("active_session"):
            return doc["active_session"]
    except Exception:
        pass
    return current_academic_year()


async def session_status(academic_year: str) -> str:
    """Return a session's status (active/archived/upcoming), or 'active' if unknown."""
    try:
        sess = await db.sessions.find_one({"session_name": academic_year}, {"_id": 0, "status": 1})
        if sess:
            return sess.get("status", "active")
    except Exception:
        pass
    return "active"


async def ensure_session_writable(academic_year: str):
    """No-op. Archived/closed sessions remain fully editable — every session
    behaves exactly like the active session. Kept so existing call sites need
    no change."""
    return


def get_fy_prefix() -> str:
    now = datetime.now()
    if now.month >= 4:
        return f"{now.year}-{str(now.year + 1)[-2:]}"
    return f"{now.year - 1}-{str(now.year)[-2:]}"


async def get_next_receipt_number() -> str:
    fy = get_fy_prefix()
    counter = await db.counters.find_one_and_update(
        {"_id": f"receipt_{fy}"},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=True
    )
    return f"REC/{fy}/{str(counter['seq']).zfill(4)}"


async def get_fee_config(class_name: str, academic_year: str, stream: Optional[str] = None) -> Optional[dict]:
    """
    Fetch the component fee config for a class + stream + year.
    Falls back to no-stream config if stream-specific one not found.
    """
    query = {"class_name": class_name, "academic_year": academic_year, "is_active": True}
    if stream:
        cfg = await db.fee_component_configs.find_one({**query, "stream": stream}, {"_id": 0})
        if cfg:
            logger.info(f"Fee config found: class={class_name} stream={stream} year={academic_year}")
            return cfg
        logger.warning(f"Fee config NOT found for class={class_name} stream={stream} year={academic_year}, trying no-stream fallback")
    # fallback — config without stream
    cfg = await db.fee_component_configs.find_one({**query, "stream": None}, {"_id": 0})
    if cfg:
        logger.info(f"Fee config found (no-stream fallback): class={class_name} year={academic_year}")
    else:
        logger.warning(f"Fee config NOT found at all: class={class_name} stream={stream} year={academic_year}")
    return cfg


async def check_sibling(student_id: str, parent_id: Optional[str], parent_email: Optional[str]) -> bool:
    """Return True if this student has an active sibling already enrolled."""
    if not parent_id and not parent_email:
        return False
    q = {"is_active": True, "student_id": {"$ne": student_id}}
    if parent_id:
        q["parent_id"] = parent_id
    elif parent_email:
        q["parent_email"] = parent_email
    return await db.students.count_documents(q) > 0


def _monthly_part_payment_error(entry: dict, paid_now: float, remaining: float):
    """Monthly fees (tuition, e-learning) are paid in full: an amount that would leave one part-paid is refused."""
    if entry.get("fee_type") == "monthly" and 0.005 < paid_now < remaining - 0.005:
        name = (entry.get("description") or "this monthly fee").replace(" (seeded due)", "")
        return HTTPException(
            status_code=400,
            detail=f"Monthly fees must be paid in full: {name} is Rs.{remaining:,.2f}, but this payment would cover only "
                   f"Rs.{paid_now:,.2f} of it. No payment was recorded. Enter an amount that covers whole monthly fees.")
    return None


async def refresh_overdue_for_student(student_id: str):
    """Mark pending ledger entries as overdue when past grace period; apply late fee."""
    student = await db.students.find_one({"student_id": student_id}, {"_id": 0})
    cfg = None
    grace_days = 0
    if student:
        cfg = await get_fee_config(
            student.get("class_name", ""),
            student.get("academic_year", current_academic_year()),
            student.get("stream")
        )
        grace_days = int(cfg.get("grace_days", 0)) if cfg else 0

    # A fee is overdue only after due_date + grace_days has passed
    effective_cutoff = (datetime.now() - timedelta(days=grace_days)).strftime("%Y-%m-%d")
    await db.student_ledger.update_many(
        {"student_id": student_id, "status": "pending", "due_date": {"$lt": effective_cutoff}},
        {"$set": {"status": "overdue"}}
    )

    # Daily fine: the class's Late Fee (Fee Configuration) is charged per day after the due date, tuition only.
    await accrue_fines({"student_id": student_id}, database=db)

    # Self-heal: remaining_balance must always equal net_amount - amount_paid for
    # any entry that still owes money. Legacy rows where a late fee bumped
    # net_amount without syncing remaining_balance would otherwise leave the late
    # fee uncollectable (a "full" collection stops at the stale balance). Correct
    # them in place on every read / payment so no student is left with a phantom
    # residual.
    async for entry in db.student_ledger.find(
        {"student_id": student_id, "status": {"$in": ["pending", "overdue", "partially_paid"]}},
        {"_id": 0, "ledger_id": 1, "net_amount": 1, "amount_paid": 1, "remaining_balance": 1},
    ):
        correct = round(float(entry.get("net_amount", 0)) - float(entry.get("amount_paid", 0) or 0), 2)
        if abs(float(entry.get("remaining_balance") or 0) - correct) > 0.005:
            await db.student_ledger.update_one(
                {"ledger_id": entry["ledger_id"]},
                {"$set": {"remaining_balance": correct}},
            )

    # Update student fee_status
    overdue = await db.student_ledger.count_documents({"student_id": student_id, "status": "overdue"})
    pending = await db.student_ledger.count_documents({"student_id": student_id, "status": {"$in": ["pending", "overdue"]}})
    if overdue > 0:
        await db.students.update_one({"student_id": student_id}, {"$set": {"fee_status": "overdue", "app_locked": True}})
    elif pending > 0:
        await db.students.update_one({"student_id": student_id}, {"$set": {"fee_status": "pending", "app_locked": False}})
    else:
        await db.students.update_one({"student_id": student_id}, {"$set": {"fee_status": "paid", "app_locked": False}})


_MONTH_SHORT = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def month_label(year_month: str) -> str:
    yr, mn = year_month.split("-")
    return f"{_MONTH_SHORT[int(mn)]} {yr}"


def admission_month_of(academic_year: str, admission_date: str = "") -> str:
    """The month billing starts for an admission: the admission month if it falls in the session, otherwise (an admission
    into a FUTURE session) the session's first month."""
    months = get_academic_year_months(academic_year)
    m = (admission_date or datetime.now().strftime("%Y-%m"))[:7]
    return m if m in months else months[0]


def admission_month_options(academic_year: str, admission_date: str = "") -> dict:
    """Every month of the session an admin can tick to collect with the admission, and which ones start ticked."""
    months = get_academic_year_months(academic_year)
    start = admission_month_of(academic_year, admission_date)
    return {"months": [{"value": m, "label": month_label(m), "before_admission": m < start} for m in months],
            "default": [start]}


def clean_selected_months(academic_year: str, months, admission_date: str = "") -> List[str]:
    """The months an admin ticked, validated against the session; the admission month when nothing is given."""
    valid = get_academic_year_months(academic_year)
    if months is None:                                   # nothing said: the first month
        return [admission_month_of(academic_year, admission_date)]
    if isinstance(months, str):                          # "none" / "" = the admin ticked no monthly fee at all
        months = [m for m in months.split(",") if m.strip() and m.strip().lower() != "none"]
    picked = sorted({str(m).strip() for m in months})
    bad = [m for m in picked if m not in valid]
    if bad:
        raise HTTPException(status_code=400, detail=f"Not a month of the {academic_year} session: {', '.join(bad)}")
    return picked


def build_admission_fee_breakdown(cfg: dict, is_sibling: bool, months: Optional[List[str]] = None) -> List[dict]:
    """
    Build the full fee breakdown for admission time:
    one-time fees + yearly fees + 1st month tuition.
    """
    sibling_adm_disc = cfg.get("sibling_admission_discount_amount", 0) if is_sibling else 0
    sibling_tuit_disc = cfg.get("sibling_tuition_discount_amount", 0) if is_sibling else 0

    items = []
    # One-time fees
    for cfg_field, label in [
        ("registration_fee", "Registration Fee"),
        ("admission_fee", "Admission Fee"),
        ("caution_deposit", "Caution Deposit (Refundable)"),
    ]:
        amount = cfg.get(cfg_field, 0)
        if amount > 0:
            discount = 0
            if cfg_field == "admission_fee" and sibling_adm_disc:
                discount = min(sibling_adm_disc, amount)  # Don't discount more than the fee amount
            items.append({
                "fee_component": CFG_FIELD_TO_COMPONENT[cfg_field],
                "fee_type": "one_time",
                "label": label,
                "gross_amount": amount,
                "discount_amount": discount,
                "net_amount": amount - discount,
                "sibling_discount_amount": discount if cfg_field == "admission_fee" else 0,
            })
    # Yearly fees
    for comp, label in [
        ("annual_charge", "Annual Charge"),
        ("activity_fee", "Activity Fee"),
        ("exam_fee", "Exam Fee"),
        ("lab_fee", "Lab Fee"),
        ("ai_robotics_fee", "AI & Robotics Fee"),
    ]:
        amount = cfg.get(comp, 0)
        if amount > 0:
            items.append({
                "fee_component": comp,
                "fee_type": "yearly",
                "label": label,
                "gross_amount": amount,
                "discount_amount": 0,
                "net_amount": amount,
                "sibling_discount_amount": 0,
            })
    # Monthly fees collected with the admission. By default just the first month ("1st Month"); when the admin has picked
    # months, one Tuition and one E-Learning row for each picked month.
    tuition = cfg.get("monthly_tuition", 0)
    e_learning = cfg.get("e_learning_fee", 0)
    tname = "Tuition + E-Learning" if cfg.get("monthly_fee_combined") else "Tuition"
    disc = min(sibling_tuit_disc, tuition) if (tuition > 0 and sibling_tuit_disc) else 0   # never more than the tuition
    if months is not None:
        for m in months:
            if tuition > 0:
                items.append({"fee_component": "tuition", "fee_type": "monthly", "month": m, "label": f"{tname} — {month_label(m)}",
                              "gross_amount": tuition, "discount_amount": disc, "net_amount": tuition - disc, "sibling_discount_amount": disc})
            if e_learning > 0:
                items.append({"fee_component": "e_learning", "fee_type": "monthly", "month": m, "label": f"E-Learning — {month_label(m)}",
                              "gross_amount": e_learning, "discount_amount": 0, "net_amount": e_learning, "sibling_discount_amount": 0})
    else:
        if tuition > 0:
            items.append({"fee_component": "tuition", "fee_type": "monthly", "label": f"{tname} (1st Month)",
                          "gross_amount": tuition, "discount_amount": disc, "net_amount": tuition - disc, "sibling_discount_amount": disc})
        if e_learning > 0:
            items.append({"fee_component": "e_learning", "fee_type": "monthly", "label": "E-Learning (1st Month)",
                          "gross_amount": e_learning, "discount_amount": 0, "net_amount": e_learning, "sibling_discount_amount": 0})
    return items


def _due_date(year_month: str, due_day: int) -> str:
    """Return YYYY-MM-{due_day} for the given year-month.
    No date shifting — due dates always match the published fee schedule.
    Overdue transitions use the grace_days from Fee Config, not admission timing."""
    yr, mn = year_month.split("-")
    return f"{yr}-{mn}-{str(due_day).zfill(2)}"


async def create_admission_ledger(student: dict, cfg: dict, academic_year: str, admission_month: str, from_month: Optional[str] = None):
    """
    Create all ledger entries for a newly admitted student:
    - One-time fees
    - Yearly fees
    - 1st month tuition
    - Remaining 11 monthly tuition entries (status=pending)
    """
    student_id = student["student_id"]
    admission_number = student.get("admission_number", "")
    class_name = student["class_name"]
    stream = student.get("stream")
    is_sibling = student.get("is_sibling", False)
    due_day = cfg.get("due_day", 10)

    sibling_adm_disc = cfg.get("sibling_admission_discount_amount", 0) if is_sibling else 0
    sibling_tuit_disc = cfg.get("sibling_tuition_discount_amount", 0) if is_sibling else 0

    all_months = get_academic_year_months(academic_year)
    # Billing normally starts at the admission month; `from_month` (an earlier month of the session) starts it sooner.
    bill_from = from_month if from_month and from_month < admission_month and from_month in all_months else admission_month
    remaining_months = get_remaining_months(academic_year, f"{bill_from}-01")

    ledger_entries = []

    # — One-time fees —
    for cfg_field, label in [
        ("registration_fee", "Registration Fee"),
        ("admission_fee", "Admission Fee"),
        ("caution_deposit", "Caution Deposit (Refundable)"),
    ]:
        gross = cfg.get(cfg_field, 0)
        if gross <= 0:
            continue
        # One-time fees (Registration, Admission, Caution Deposit) are charged ONCE per student.
        # Skip if the student already has this fee in ANY class/year — even if paid in a previous class.
        if await db.student_ledger.find_one({"student_id": student_id, "fee_component": CFG_FIELD_TO_COMPONENT[cfg_field]}, {"_id": 1}):
            continue
        disc = 0
        disc_reason = None
        if cfg_field == "admission_fee" and sibling_adm_disc > 0:
            disc = min(sibling_adm_disc, gross)  # Don't discount more than the fee
            disc_reason = f"Sibling discount (Rs.{disc})" if disc > 0 else None
        net = gross - disc
        due_date = _due_date(admission_month, due_day)
        entry = StudentLedgerEntry(
            student_id=student_id,
            admission_number=admission_number,
            class_name=class_name,
            stream=stream,
            academic_year=academic_year,
            fee_component=CFG_FIELD_TO_COMPONENT[cfg_field],
            fee_type="one_time",
            description=label,
            gross_amount=gross,
            concession_amount=disc,
            concession_reason=disc_reason,
            net_amount=net,
            due_date=due_date,
            status="pending",
        )
        ledger_entries.append(entry)

    # — Yearly fees —
    for comp, label in [
        ("annual_charge", "Annual Charge"),
        ("activity_fee", "Activity Fee"),
        ("exam_fee", "Exam Fee"),
        ("lab_fee", "Lab Fee"),
        ("ai_robotics_fee", "AI & Robotics Fee"),
    ]:
        gross = cfg.get(comp, 0)
        if gross <= 0:
            continue
        if await db.student_ledger.find_one({"student_id": student_id, "fee_component": comp, "academic_year": academic_year, "class_name": class_name}, {"_id": 1}):
            continue
        due_date = _due_date(admission_month, due_day)
        entry = StudentLedgerEntry(
            student_id=student_id,
            admission_number=admission_number,
            class_name=class_name,
            stream=stream,
            academic_year=academic_year,
            fee_component=comp,
            fee_type="yearly",
            description=f"{label} {academic_year}",
            gross_amount=gross,
            net_amount=gross,
            due_date=due_date,
            status="pending",
        )
        ledger_entries.append(entry)

    # — Monthly tuition (all remaining months) —
    tuition = cfg.get("monthly_tuition", 0)
    if tuition > 0:
        disc_amt = min(sibling_tuit_disc, tuition) if sibling_tuit_disc > 0 else 0  # Don't discount more than tuition
        disc_reason = f"Sibling discount (Rs.{disc_amt})" if disc_amt > 0 else None
        # the student's standing monthly discount (Apply Discount) also applies to months added later in the session
        standing = (student.get("fee_discounts") or {}).get("tuition") or {}
        extra = min(float(standing.get("amount", 0) or 0), tuition - disc_amt) if standing else 0
        if extra > 0:
            disc_amt = round(disc_amt + extra, 2)
            disc_reason = f"{disc_reason} + {standing.get('reason')}" if disc_reason else (standing.get("reason") or "Discount")
        net_tuition = tuition - disc_amt

        for month_str in remaining_months:
            existing = await db.student_ledger.find_one({
                "student_id": student_id,
                "fee_component": "tuition",
                "month": month_str,
                "academic_year": academic_year
            }, {"_id": 0})
            if existing:
                continue
            yr, mn = month_str.split("-")
            due_date = _due_date(month_str, due_day)
            month_names = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
                           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
            desc = f"{'Tuition + E-Learning' if cfg.get('monthly_fee_combined') else 'Tuition'} — {month_names[int(mn)]} {yr}"
            entry = StudentLedgerEntry(
                student_id=student_id,
                admission_number=admission_number,
                class_name=class_name,
                stream=stream,
                academic_year=academic_year,
                fee_component="tuition",
                fee_type="monthly",
                description=desc,
                month=month_str,
                gross_amount=tuition,
                concession_amount=disc_amt,
                concession_reason=disc_reason,
                net_amount=net_tuition,
                due_date=due_date,
                status="pending",
            )
            ledger_entries.append(entry)

    # — Monthly E-Learning (all remaining months, no sibling discount) —
    e_learning = cfg.get("e_learning_fee", 0)
    if e_learning > 0:
        month_names = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
                       "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        for month_str in remaining_months:
            if await db.student_ledger.find_one({
                "student_id": student_id,
                "fee_component": "e_learning",
                "month": month_str,
                "academic_year": academic_year,
            }, {"_id": 1}):
                continue
            yr, mn = month_str.split("-")
            ledger_entries.append(StudentLedgerEntry(
                student_id=student_id,
                admission_number=admission_number,
                class_name=class_name,
                stream=stream,
                academic_year=academic_year,
                fee_component="e_learning",
                fee_type="monthly",
                description=f"E-Learning — {month_names[int(mn)]} {yr}",
                month=month_str,
                gross_amount=e_learning,
                net_amount=e_learning,
                due_date=_due_date(month_str, due_day),
                status="pending",
            ))

    # Bulk insert
    if ledger_entries:
        docs = []
        for e in ledger_entries:
            d = e.model_dump()
            d["created_at"] = d["created_at"].isoformat()
            docs.append(d)
        await db.student_ledger.insert_many(docs)

    return len(ledger_entries)


# ─── Fee Component Config endpoints ──────────────────────────────────────────

@router.get("/fees/components")
async def list_fee_component_configs(
    request: Request,
    academic_year: Optional[str] = None,
    class_name: Optional[str] = None,
):
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    academic_year = await enforce_session_scope(user, request, academic_year, admin_all_sessions=True)
    query = {"is_active": True}
    if academic_year:
        query["academic_year"] = academic_year
    if class_name:
        query["class_name"] = class_name
    configs = await db.fee_component_configs.find(query, {"_id": 0}).sort(
        [("class_name", 1), ("stream", 1)]
    ).to_list(500)
    return configs


async def _institution_fine() -> Optional[dict]:
    """The institution-wide daily fine: one rate for every class and session, kept identical on every active fee
    configuration so the fine engine (which reads each student's class configuration) always sees the same rule."""
    cfg = await db.fee_component_configs.find_one(
        {"is_active": True, "late_fee_enabled": True, "late_fee": {"$gt": 0}}, {"_id": 0},
        sort=[("fine_go_live_date", 1)])
    return cfg


async def _apply_institution_fine(rate: float, keep_config_id: Optional[str] = None):
    """Set (or switch off, rate 0) the daily fine on every active fee configuration. The go-live date is kept when the
    fine was already on, otherwise it is today: fees already overdue that day start at Rs.0."""
    on = rate > 0
    existing = await _institution_fine()
    go_live = (existing or {}).get("fine_go_live_date") if on else None
    go_live = (go_live or date.today().isoformat()) if on else None
    await db.fee_component_configs.update_many(
        {"is_active": True},
        {"$set": {"late_fee": rate, "late_fee_enabled": on, "fine_go_live_date": go_live}})


@router.post("/fees/components")
async def create_fee_component_config(request: Request):
    """Create or replace fee component config for a class+stream+year."""
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    body = await request.json()

    if user["role"] == UserRole.ACCOUNTANT and not can_give_discount(user) and any(float(body.get(k) or 0) for k in (
            "sibling_admission_discount_amount", "sibling_tuition_discount_amount")):
        raise HTTPException(status_code=403, detail="Giving discounts is switched off for your account. Ask an admin to enable it.")

    if user["role"] == UserRole.ACCOUNTANT and float(body.get("late_fee") or 0) > 0:
        raise HTTPException(status_code=403, detail="The daily fine can only be configured by an admin.")

    academic_year = body.get("academic_year", current_academic_year())
    class_name = body.get("class_name")
    # Normalize empty string / falsy to None so the de-dupe match below treats
    # "no stream" consistently — otherwise stream="" and stream=null are seen as
    # two different configs and duplicates pile up.
    stream = body.get("stream") or None

    if not class_name:
        raise HTTPException(status_code=400, detail="class_name is required")

    validate_academic_year(academic_year)  # #14
    validate_fee_amounts(body)             # #13

    prev_cfg = await db.fee_component_configs.find_one(
        {"class_name": class_name, "stream": stream, "academic_year": academic_year, "is_active": True}, {"_id": 0})
    # The fine is institution-wide: a new or re-saved configuration inherits it, and an admin who enters a rate here
    # sets it for every class (applied after the insert below).
    inst = await _institution_fine()
    body_rate = float(body.get("late_fee") or 0)
    admin_sets_fine = body_rate > 0 and (not inst or body_rate != float(inst.get("late_fee") or 0))
    eff_rate = body_rate if admin_sets_fine else float((inst or {}).get("late_fee") or 0)
    fine_on = eff_rate > 0
    fine_go_live = ((inst or {}).get("fine_go_live_date") if inst else None) or (date.today().isoformat() if fine_on else None)

    # Deactivate existing config for this class+stream+year
    await db.fee_component_configs.update_many(
        {"class_name": class_name, "stream": stream, "academic_year": academic_year},
        {"$set": {"is_active": False}}
    )

    cfg = FeeComponentConfig(
        class_name=class_name,
        stream=stream,
        academic_year=academic_year,
        registration_fee=float(body.get("registration_fee", 0)),
        admission_fee=float(body.get("admission_fee", 0)),
        caution_deposit=float(body.get("caution_deposit", 0)),
        annual_charge=float(body.get("annual_charge", 0)),
        activity_fee=float(body.get("activity_fee", 0)),
        exam_fee=float(body.get("exam_fee", 0)),
        lab_fee=float(body.get("lab_fee", 0)),
        ai_robotics_fee=float(body.get("ai_robotics_fee", 0)),
        monthly_tuition=float(body.get("monthly_tuition", 0)),
        e_learning_fee=0.0 if body.get("monthly_fee_combined") else float(body.get("e_learning_fee", 0)),
        monthly_fee_combined=bool(body.get("monthly_fee_combined", False)),
        upgradation_fee=float(body.get("upgradation_fee", 0)),
        due_day=int(body.get("due_day", 10)),
        late_fee=eff_rate,
        late_fee_enabled=fine_on,
        fine_go_live_date=fine_go_live,
        sibling_admission_discount_amount=float(body.get("sibling_admission_discount_amount", 0)),
        sibling_tuition_discount_amount=float(body.get("sibling_tuition_discount_amount", 0)),
        notes=body.get("notes"),
        created_by=user["user_id"],
    )
    d = cfg.model_dump()
    d["created_at"] = d["created_at"].isoformat()
    await db.fee_component_configs.insert_one(d)
    d.pop("_id", None)
    if admin_sets_fine:
        await _apply_institution_fine(eff_rate)
        await accrue_fines()
        d["late_fee"], d["late_fee_enabled"] = eff_rate, True

    await create_audit_log("fee_component_config", cfg.config_id, "create", {
        "class_name": class_name, "stream": stream, "academic_year": academic_year
    }, user)
    return d


@router.put("/fees/components/{config_id}")
async def update_fee_component_config(config_id: str, request: Request):
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    body = await request.json()

    cfg = await db.fee_component_configs.find_one({"config_id": config_id}, {"_id": 0})
    if not cfg:
        raise HTTPException(status_code=404, detail="Fee config not found")

    validate_fee_amounts(body)  # #13

    if user["role"] == UserRole.ACCOUNTANT and not can_give_discount(user) and any(
            k in body and float(body.get(k) or 0) != float(cfg.get(k) or 0)
            for k in ("sibling_admission_discount_amount", "sibling_tuition_discount_amount")):
        raise HTTPException(status_code=403, detail="Giving discounts is switched off for your account. Ask an admin to enable it.")

    if user["role"] == UserRole.ACCOUNTANT and "late_fee" in body and float(body.get("late_fee") or 0) != float(cfg.get("late_fee") or 0):
        raise HTTPException(status_code=403, detail="The daily fine can only be configured by an admin.")

    # Identity fields (class / stream / year) are editable from the dialog too —
    # previously they were dropped, so changing the stream silently did nothing.
    # Normalize stream ("" -> None) and de-dupe: deactivate any OTHER active
    # config that would collide with the new class+stream+year.
    new_class = body.get("class_name") or cfg["class_name"]
    new_stream = (body.get("stream") if "stream" in body else cfg.get("stream")) or None
    new_year = body.get("academic_year") or cfg["academic_year"]
    validate_academic_year(new_year)  # #14
    await db.fee_component_configs.update_many(
        {"class_name": new_class, "stream": new_stream, "academic_year": new_year,
         "config_id": {"$ne": config_id}, "is_active": True},
        {"$set": {"is_active": False}}
    )

    allowed_fields = [
        "registration_fee", "admission_fee", "caution_deposit",
        "annual_charge", "activity_fee", "exam_fee", "lab_fee", "ai_robotics_fee",
        "monthly_tuition", "e_learning_fee", "monthly_fee_combined", "upgradation_fee",
        "due_day", "late_fee", "late_fee_enabled",
        "sibling_admission_discount_amount", "sibling_tuition_discount_amount", "notes"
    ]
    update = {k: body[k] for k in allowed_fields if k in body}
    if update.get("monthly_fee_combined") or (cfg.get("monthly_fee_combined") and "monthly_fee_combined" not in update):
        update["e_learning_fee"] = 0            # the one monthly amount already includes e-learning
    fine_rate_changed = "late_fee" in body and float(body.get("late_fee") or 0) != float(cfg.get("late_fee") or 0)
    update.pop("late_fee", None)            # the fine is institution-wide: handled below for every configuration
    update.pop("late_fee_enabled", None)
    update["copy_untouched"] = False      # edited by hand: it is no longer an untouched copy (matters when deleting a session)
    update["class_name"] = new_class
    update["stream"] = new_stream
    update["academic_year"] = new_year
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    await db.fee_component_configs.update_one({"config_id": config_id}, {"$set": update})
    if fine_rate_changed:
        await _apply_institution_fine(float(body.get("late_fee") or 0))
        await accrue_fines()

    updated = await db.fee_component_configs.find_one({"config_id": config_id}, {"_id": 0})
    await create_audit_log("fee_component_config", config_id, "update", update, user)
    return updated


@router.delete("/fees/components/{config_id}")
async def delete_fee_component_config(config_id: str, request: Request):
    """Permanently remove a fee component config (admin 'Remove' action)."""
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    cfg = await db.fee_component_configs.find_one({"config_id": config_id}, {"_id": 0})
    if not cfg:
        raise HTTPException(status_code=404, detail="Fee config not found")
    await db.fee_component_configs.delete_one({"config_id": config_id})
    await create_audit_log("fee_component_config", config_id, "delete", {
        "class_name": cfg.get("class_name"), "stream": cfg.get("stream"),
        "academic_year": cfg.get("academic_year"),
    }, user)
    return {"message": "Fee configuration deleted", "config_id": config_id}


@router.post("/fees/components/increase")
async def apply_annual_increase(request: Request):
    """
    Apply a percentage increase to all fee amounts for a given academic year,
    creating new configs for the next session.
    """
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    body = await request.json()

    from_year = body.get("from_year", current_academic_year())
    increase_pct = float(body.get("increase_percent", 10))
    class_names = body.get("class_names")  # None = all classes

    if not (0 < increase_pct <= 100):
        raise HTTPException(status_code=400, detail="increase_percent must be 1–100")

    # Build next year string
    start = int(from_year.split("-")[0])
    to_year = f"{start + 1}-{start + 2}"

    query = {"academic_year": from_year, "is_active": True}
    if class_names:
        query["class_name"] = {"$in": class_names}

    source_configs = await db.fee_component_configs.find(query, {"_id": 0}).to_list(500)
    if not source_configs:
        raise HTTPException(status_code=404, detail=f"No configs found for {from_year}")

    factor = 1 + increase_pct / 100
    fee_fields = [
        "registration_fee", "admission_fee", "caution_deposit",
        "annual_charge", "activity_fee", "exam_fee", "lab_fee", "ai_robotics_fee",
        "monthly_tuition", "e_learning_fee", "upgradation_fee", "late_fee"
    ]
    created = 0
    for src in source_configs:
        # Deactivate existing for to_year
        await db.fee_component_configs.update_many(
            {"class_name": src["class_name"], "stream": src.get("stream"), "academic_year": to_year},
            {"$set": {"is_active": False}}
        )
        new_cfg = {k: src[k] for k in src if k not in ("_id", "config_id", "created_at", "updated_at")}
        new_cfg["config_id"] = f"fcc_{uuid.uuid4().hex[:10]}"
        new_cfg["academic_year"] = to_year
        new_cfg["created_by"] = user["user_id"]
        new_cfg["created_at"] = datetime.now(timezone.utc).isoformat()
        new_cfg["updated_at"] = None
        for f in fee_fields:
            if f in new_cfg and new_cfg[f] > 0:
                new_cfg[f] = round(new_cfg[f] * factor, 2)
        new_cfg["notes"] = f"Auto-generated from {from_year} with {increase_pct}% increase"
        await db.fee_component_configs.insert_one(new_cfg)
        created += 1

    return {
        "message": f"Created {created} fee configs for {to_year} with {increase_pct}% increase",
        "from_year": from_year,
        "to_year": to_year,
        "configs_created": created
    }


@router.post("/fees/components/ensure-defaults")
async def ensure_default_fee_configs(request: Request):
    """
    Ensure fee configurations exist for all classes in current academic year.
    If missing, creates them from default seed data.
    Useful when upgrading or fixing missing fee configs.
    """
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    academic_year = current_academic_year()
    
    # Default fee configuration values (from seed_fee_structure_2025_26.py)
    COMMON = {
        "registration_fee": 500,
        "admission_fee": 2500,
        "caution_deposit": 1000,
        "annual_charge": 3600,
        "upgradation_fee": 0,
        "due_day": 10,
        "late_fee": 0,
        "late_fee_enabled": False,
        "sibling_admission_discount_amount": 1000,
        "sibling_tuition_discount_amount": 300,
    }
    
    CLASS_FEES = {
        "SF. JR.": {"activity_fee": 1500, "exam_fee": 300, "lab_fee": 0, "ai_robotics_fee": 0, "monthly_tuition": 1000},
        "SF. SR.": {"activity_fee": 1500, "exam_fee": 300, "lab_fee": 0, "ai_robotics_fee": 0, "monthly_tuition": 1000},
        "LKG": {"activity_fee": 2000, "exam_fee": 300, "lab_fee": 0, "ai_robotics_fee": 0, "monthly_tuition": 1100},
        "UKG": {"activity_fee": 2000, "exam_fee": 300, "lab_fee": 0, "ai_robotics_fee": 0, "monthly_tuition": 1100},
        "1st": {"activity_fee": 2400, "exam_fee": 300, "lab_fee": 1500, "ai_robotics_fee": 0, "monthly_tuition": 1150},
        "2nd": {"activity_fee": 2400, "exam_fee": 300, "lab_fee": 1500, "ai_robotics_fee": 0, "monthly_tuition": 1150},
        "3rd": {"activity_fee": 2900, "exam_fee": 300, "lab_fee": 1500, "ai_robotics_fee": 0, "monthly_tuition": 1250},
        "4th": {"activity_fee": 2900, "exam_fee": 300, "lab_fee": 1500, "ai_robotics_fee": 0, "monthly_tuition": 1250},
        "5th": {"activity_fee": 3400, "exam_fee": 300, "lab_fee": 1500, "ai_robotics_fee": 0, "monthly_tuition": 1350},
        "6th": {"activity_fee": 3400, "exam_fee": 300, "lab_fee": 1500, "ai_robotics_fee": 0, "monthly_tuition": 1350},
        "7th": {"activity_fee": 3900, "exam_fee": 300, "lab_fee": 1500, "ai_robotics_fee": 0, "monthly_tuition": 1400},
        "8th": {"activity_fee": 3900, "exam_fee": 300, "lab_fee": 1500, "ai_robotics_fee": 0, "monthly_tuition": 1400},
        "9th": {"activity_fee": 4500, "exam_fee": 450, "lab_fee": 1500, "ai_robotics_fee": 2400, "monthly_tuition": 1900},
        "10th": {"activity_fee": 4500, "exam_fee": 450, "lab_fee": 1500, "ai_robotics_fee": 2400, "monthly_tuition": 1900},
    }
    
    now = datetime.now(timezone.utc).isoformat()
    created = 0
    skipped = 0
    
    for class_name, overrides in CLASS_FEES.items():
        # Check if config already exists
        existing = await db.fee_component_configs.find_one({
            "class_name": class_name,
            "stream": None,
            "academic_year": academic_year,
            "is_active": True
        }, {"_id": 0})
        
        if existing:
            skipped += 1
            continue
        
        # Create new config
        cfg = {
            "config_id": f"fcc_{uuid.uuid4().hex[:10]}",
            "class_name": class_name,
            "stream": None,
            "academic_year": academic_year,
            **COMMON,
            **overrides,
            "is_active": True,
            "notes": "Auto-created by ensure-defaults endpoint",
            "created_by": user["user_id"],
            "created_at": now,
        }
        await db.fee_component_configs.insert_one(cfg)
        created += 1
        logger.info(f"Created missing fee config for {class_name}")
    
    await create_audit_log("fee_component_config", "batch", "ensure_defaults", {
        "academic_year": academic_year,
        "created": created,
        "skipped": skipped
    }, user)
    
    return {
        "message": f"Ensured fee configs for {academic_year}",
        "created": created,
        "skipped": skipped,
        "academic_year": academic_year
    }


# ─── Student Ledger endpoints ─────────────────────────────────────────────────

@router.get("/fees/ledger/{student_id}")
async def get_student_ledger(student_id: str, request: Request):
    user = await get_current_user(request)

    # Role checks
    if user["role"] == UserRole.PARENT:
        # Use both parent_email (primary) and parent_id (legacy fallback) to locate children
        children = await db.students.find(
            {"$or": [{"parent_email": user["email"]}, {"parent_id": user["user_id"]}], "is_active": True},
            {"_id": 0, "student_id": 1}
        ).to_list(20)
        if student_id not in {c["student_id"] for c in children}:
            raise HTTPException(status_code=403, detail="Not authorized. This student is not linked to your account.")
    elif user["role"] == UserRole.STUDENT:
        stu = await db.students.find_one({"user_id": user["user_id"]}, {"_id": 0, "student_id": 1})
        if not stu or stu["student_id"] != student_id:
            raise HTTPException(status_code=403, detail="Not authorized. You can only view your own fees.")
    elif user["role"] == UserRole.TEACHER:
        raise HTTPException(status_code=403, detail="Teachers cannot access student fee data.")

    student = await db.students.find_one({"student_id": student_id}, {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    # Apply overdue transitions AND late fees at read time so the ledger the user
    # sees already reflects any late fee owed. Previously late fees were only
    # applied later, inside /fees/pay, so the displayed amount (and the total the
    # collect dialog summed) was short by the late fee — leaving a residual equal
    # to the late fee after "collect all". This also self-heals any stale
    # remaining_balance left by the old behaviour.
    await refresh_overdue_for_student(student_id)

    # Non-admins (parent/student viewing their own ledger) are pinned to the
    # active session; admins keep their viewed session (or None = all entries).
    sess = await enforce_session_scope(user, request, admin_all_sessions=True)
    if sess:
        # Current session: all entries. Previous sessions: only unpaid dues.
        ledger_filter = {"student_id": student_id, "$or": [
            {"academic_year": sess},
            {"academic_year": {"$ne": sess}, "status": {"$in": ["pending", "overdue"]}},
        ]}
    else:
        ledger_filter = {"student_id": student_id}
    entries = await db.student_ledger.find(
        ledger_filter, {"_id": 0}
    ).sort([("fee_type", 1), ("due_date", 1)]).to_list(500)

    for e in entries:
        if isinstance(e.get("description"), str):
            e["description"] = e["description"].replace(" (seeded due)", "")

    # Auto-generate ledger entries when a student has none (e.g. seeded before fee config existed)
    if not entries:
        academic_year_val = student.get("academic_year", current_academic_year())
        cfg = await get_fee_config(student["class_name"], academic_year_val, student.get("stream"))
        if cfg:
            admission_date = student.get("admission_date", datetime.now().strftime("%Y-%m-%d"))
            admission_month = admission_date[:7]
            generated = await create_admission_ledger(student, cfg, academic_year_val, admission_month)
            if generated > 0:
                entries = await db.student_ledger.find(
                    {"student_id": student_id}, {"_id": 0}
                ).sort([("fee_type", 1), ("due_date", 1)]).to_list(500)
                logger.info("Auto-generated %d ledger entries for student %s", generated, student_id)
        else:
            logger.warning("No fee config found for student %s class=%s year=%s — cannot auto-generate ledger",
                           student_id, student["class_name"], student.get("academic_year"))

    payments = await db.fee_payments.find(
        {"student_id": student_id, **({"academic_year": sess} if sess else {})}, {"_id": 0}
    ).sort("payment_date", -1).to_list(500)

    # Summaries
    total_gross = round(sum(e["gross_amount"] for e in entries), 2)
    total_concession = round(sum(e.get("concession_amount", 0) for e in entries), 2)
    total_late_fees = round(sum(e.get("late_fee_applied", 0) for e in entries), 2)
    total_paid_amount = round(sum(p["amount"] for p in payments), 2)
    total_pending, total_overdue = ledger_due_totals(entries)
    months_paid = sum(1 for e in entries if e["fee_component"] == "tuition" and e["status"] == "paid")
    months_pending = sum(1 for e in entries if e["fee_component"] == "tuition" and e["status"] in ["pending", "overdue", "partially_paid"])

    # Group by fee_type for display
    grouped = {"one_time": [], "yearly": [], "monthly": []}
    for e in entries:
        ft = e.get("fee_type", "monthly")
        grouped.get(ft, grouped["monthly"]).append(e)
    # Unpaid fee heads first, paid ones at the bottom, each section by due date (display order only)
    grouped = {k: ledger_list_order(v) for k, v in grouped.items()}

    return {
        "student": {
            "student_id": student["student_id"],
            "name": f"{student['first_name']} {student['last_name']}",
            "admission_number": student.get("admission_number", ""),
            "class_name": student["class_name"],
            "section": student["section"],
            "stream": student.get("stream"),
            "academic_year": student.get("academic_year", ""),
            "fee_status": student.get("fee_status", "pending"),
            "fee_discounts": student.get("fee_discounts") or {},
        },
        "summary": {
            "total_gross": total_gross,
            "total_concession": total_concession,
            "total_late_fees": total_late_fees,
            "total_paid": total_paid_amount,
            "total_pending": total_pending,
            "total_overdue": total_overdue,
            "months_paid": months_paid,
            "months_pending": months_pending,
        },
        "ledger": grouped,
        "payments": payments,
    }


@router.post("/fees/clear-locks/{student_id}")
async def clear_payment_locks(student_id: str, request: Request):
    """Admin: release all stale payment locks for a student."""
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    result = await db.student_ledger.update_many(
        {"student_id": student_id, "payment_lock": {"$exists": True}},
        {"$unset": {"payment_lock": ""}}
    )
    return {"cleared": result.modified_count}


@router.post("/fees/ledger/generate/{student_id}")
async def generate_student_ledger(student_id: str, request: Request):
    """Admin: create any missing ledger entries for a student (idempotent)."""
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)

    student = await db.students.find_one({"student_id": student_id}, {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    academic_year = student.get("academic_year", current_academic_year())
    cfg = await get_fee_config(student["class_name"], academic_year, student.get("stream"))
    if not cfg:
        raise HTTPException(status_code=404, detail="No fee config found for this class/year")

    admission_date = student.get("admission_date", datetime.now().strftime("%Y-%m-%d"))
    admission_month = admission_date[:7]

    created = await create_admission_ledger(student, cfg, academic_year, admission_month)
    return {"message": f"Generated {created} ledger entries", "student_id": student_id}


# ─── Admission Fee Collection ─────────────────────────────────────────────────

NO_PENDING_ADMISSION_FEES = "No pending admission fees found"


class _FeesAlreadyTaken(Exception):
    """Raised inside the payment transaction when an entry was changed by another request after this one read it."""


async def _note_admission_payment_failure(student_id, reason):
    """Remember on the admission that its payment was refused and why (so the screen and the Unpaid Admission Payments report can show
    it). Only the onboarding record is touched - no payment or ledger entry is ever written here."""
    if not student_id:
        return
    await db.onboarding.update_many(
        {"student_id": student_id},
        {"$set": {"admission_payment_status": "failed", "admission_payment_error": str(reason)[:500],
                  "admission_payment_failed_at": datetime.now(timezone.utc).isoformat()},
         "$inc": {"admission_payment_attempts": 1}})


async def _sync_admission_payment_status(student_id):
    """After a payment made from the Fees page: once no one-time / yearly fee is owing any more, an admission still marked pending /
    failed / partial becomes paid. Admissions from before this status existed (no status at all) are left exactly as they were."""
    if await db.student_ledger.count_documents({"student_id": student_id, "fee_type": {"$in": ["one_time", "yearly"]},
                                                "status": {"$in": ["pending", "overdue"]}}) == 0:
        await db.onboarding.update_many(
            {"student_id": student_id, "status": "completed", "admission_payment_status": {"$in": ["pending", "failed", "partial"]}},
            {"$set": {"admission_payment_status": "paid", "admission_payment_error": None}})


@router.post("/fees/admission-payment")
async def record_admission_payment(request: Request):
    """
    Record the admission-time payment:
    one-time fees + yearly fees + 1st month tuition.
    Marks those ledger entries as paid and generates a receipt.
    A refused payment (duplicate reference, bad amount, ...) is noted on the admission as Payment Failed with the reason, and the
    same call can simply be made again once it is corrected: only entries still unpaid are picked up, so nothing is collected twice.
    """
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    body = await request.json()
    try:
        return await _record_admission_payment(user, body)
    except HTTPException as e:
        # "nothing left to pay" is not a failure (the fees are already paid); a missing student has no admission to note it on
        if e.status_code in (400, 409, 422) and e.detail != NO_PENDING_ADMISSION_FEES:
            await _note_admission_payment_failure(body.get("student_id"), e.detail)
        raise


async def _record_admission_payment(user: dict, body: dict):
    student_id = body.get("student_id")
    payment_method = body.get("payment_method", "cash")
    transaction_id = body.get("transaction_id")
    remarks = body.get("remarks", "Admission fee collection")
    split_payments = body.get("split_payments")

    student = await db.students.find_one({"student_id": student_id}, {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    # Fetch pending one-time + yearly + first-month tuition
    academic_year = student.get("academic_year", current_academic_year())
    # Closed/archived sessions remain editable for fees (admin may collect or
    # adjust dues for prior years). No archive block here.
    all_months = get_academic_year_months(academic_year)
    first_month = all_months[0]
    admission_month = student.get("admission_date", "")[:7] or first_month

    pending_entries = await db.student_ledger.find({
        "student_id": student_id,
        "academic_year": academic_year,          # this admission's session only
        "status": {"$in": ["pending", "overdue"]},
        "fee_type": {"$in": ["one_time", "yearly"]}
    }, {"_id": 0}).to_list(100)

    # Plus the monthly fees (tuition + e-learning) of the months the admin selected for this admission. With no selection
    # it is the first month - the admission month, or the session's first month when admitting into a FUTURE session
    # (looking only for the admission month found nothing there, so the monthly fees were left unpaid).
    months_sel = clean_selected_months(academic_year, body.get("months"), student.get("admission_date", ""))
    monthly = await db.student_ledger.find({
        "student_id": student_id,
        "fee_component": {"$in": ["tuition", "e_learning"]},
        "month": {"$in": months_sel},
        "academic_year": academic_year,
        "status": {"$in": ["pending", "overdue"]},      # an earlier month is already past its due date
    }, {"_id": 0}).to_list(200)
    pending_entries.extend(monthly)

    if not pending_entries:
        raise HTTPException(status_code=400, detail=NO_PENDING_ADMISSION_FEES)

    # Oldest-first, so a partial amount clears the earliest dues first.
    pending_entries.sort(key=lambda e: (e.get("due_date") or "", e.get("fee_type") or ""))
    total_amount = round(sum(float(e["net_amount"]) - float(e.get("amount_paid") or 0) for e in pending_entries), 2)

    # Optional partial collection: an `amount` smaller than the full admission
    # total is spread across the pending entries oldest-first — fully-covered
    # entries become 'paid', the boundary entry is left partially paid, and the
    # remainder stay pending. Omit `amount` to collect the full total.
    partial_amount = body.get("amount")
    if partial_amount is not None:
        try:
            partial_amount = round(float(partial_amount), 2)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid amount")
        if partial_amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be greater than 0")
        if partial_amount > total_amount + 0.01:
            raise HTTPException(status_code=400,
                detail=f"Amount Rs.{partial_amount:,.2f} exceeds total due Rs.{total_amount:,.2f}")
        collect_total = partial_amount
    else:
        collect_total = total_amount
    is_partial = collect_total < total_amount - 0.01

    # Monthly fees (the first month's tuition / e-learning) cannot be part-paid: refuse before anything is written.
    left = collect_total
    for e in pending_entries:
        due_here = round(float(e["net_amount"]) - float(e.get("amount_paid") or 0), 2)
        take = round(min(left, due_here), 2) if left > 0.005 else 0.0
        err = _monthly_part_payment_error(e, take, due_here)
        if err:
            raise err
        left = round(left - take, 2)

    today = datetime.now().strftime("%Y-%m-%d")
    # The date the money was taken: today unless a past date was chosen (back-dated). Never a future date.
    pay_date = today
    custom_date = str(body.get("payment_date") or "").strip()[:10]
    if custom_date:
        try:
            if datetime.strptime(custom_date, "%Y-%m-%d").date() > datetime.now().date():
                raise HTTPException(status_code=400, detail="The payment date cannot be in the future.")
        except ValueError:
            raise HTTPException(status_code=400, detail="Enter a valid payment date.")
        pay_date = custom_date
    receipt_number = await get_next_receipt_number()

    # Spread the collected amount across entries, oldest first.
    pending_updates = []   # (ledger_id, set_doc, pay_here) — payment_id stamped after FeePayment
    covered_entries = []
    remaining_to_apply = collect_total
    for entry in pending_entries:
        if remaining_to_apply <= 0.005:
            break
        net = float(entry["net_amount"])
        prev_paid = float(entry.get("amount_paid") or 0)
        entry_remaining = round(net - prev_paid, 2)
        if entry_remaining <= 0:
            continue
        pay_here = min(remaining_to_apply, entry_remaining)
        new_paid = round(prev_paid + pay_here, 2)
        new_remaining = round(net - new_paid, 2)
        covered_entries.append(entry)
        if new_remaining < 0.005:
            set_doc = {"status": "paid", "amount_paid": new_paid, "remaining_balance": 0,
                       "paid_date": pay_date, "receipt_number": receipt_number}
        else:
            past_due = bool(entry.get("due_date") and entry["due_date"] < today)
            set_doc = {"status": "overdue" if past_due else "pending",
                       "amount_paid": new_paid, "remaining_balance": new_remaining,
                       "paid_date": pay_date, "receipt_number": receipt_number}
        pending_updates.append((entry["ledger_id"], set_doc, round(pay_here, 2)))
        remaining_to_apply = round(remaining_to_apply - pay_here, 2)

    payment = FeePayment(
        student_id=student_id,
        installment_ids=[e["ledger_id"] for e in covered_entries],
        amount=collect_total,
        payment_method=payment_method,
        transaction_id=transaction_id,
        collected_by=user["user_id"],
        remarks=remarks,
        academic_year=academic_year,
    )
    pay_dict = payment.model_dump()
    pay_dict["receipt_number"] = receipt_number
    pay_dict["payment_date"] = pay_date
    pay_dict["created_at"] = pay_dict["created_at"].isoformat()

    # Split-payment breakdown — sums must equal the amount actually collected.
    if split_payments and isinstance(split_payments, dict):
        try:
            split_total = round(sum(float(v) for v in split_payments.values()), 2)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid split_payments format")
        if abs(split_total - collect_total) > 0.01:
            raise HTTPException(status_code=400,
                detail=f"Split payment total ({split_total}) does not match collected amount ({collect_total})")
        pay_dict["split_payments"] = {k: float(v) for k, v in split_payments.items() if float(v) > 0}

    paid_before = {e["ledger_id"]: float(e.get("amount_paid") or 0) for e in covered_entries}
    ledger_updates = [
        UpdateOne(
            {"ledger_id": lid, "status": {"$in": ["pending", "overdue"]},
             "amount_paid": ({"$in": [0, 0.0, None]} if paid_before.get(lid, 0) <= 0 else paid_before[lid])},
            {
                "$set": {**doc, "payment_id": payment.payment_id},
                "$push": {"payment_allocations": {"payment_id": payment.payment_id, "amount": pay_here}},
            }
        )
        for lid, doc, pay_here in pending_updates
    ]
    taken_msg = ("These admission fees were just paid by another request. Nothing was collected twice - refresh the student's fees "
                 "to see the payment that was recorded.")

    try:
        async with await mongo_client.start_session() as session:
            async with session.start_transaction():
                await db.fee_payments.insert_one(pay_dict, session=session)
                res = await db.student_ledger.bulk_write(ledger_updates, session=session)
                if res.matched_count != len(ledger_updates):
                    raise _FeesAlreadyTaken()              # leaves the block, which aborts the transaction
    except DuplicateKeyError:
        raise await _duplicate_transaction_error_for(transaction_id)
    except _FeesAlreadyTaken:
        raise HTTPException(status_code=409, detail=taken_msg)
    except Exception:
        # Replica set not available (standalone dev instance) — fall back to non-atomic
        try:
            await db.fee_payments.insert_one(pay_dict)
        except DuplicateKeyError:
            raise await _duplicate_transaction_error_for(transaction_id)
        res = await db.student_ledger.bulk_write(ledger_updates)
        if res.matched_count != len(ledger_updates):
            # some entries had already been paid by someone else: take back only the payment record THIS call just wrote
            await db.fee_payments.delete_one({"payment_id": payment.payment_id})
            keys = ("status", "amount_paid", "remaining_balance", "paid_date", "receipt_number", "payment_id")
            for e in covered_entries:           # put back exactly what this call had changed (only entries carrying this payment)
                await db.student_ledger.update_one(
                    {"ledger_id": e["ledger_id"], "payment_id": payment.payment_id},
                    {"$set": {k: e[k] for k in keys if k in e}, "$unset": {k: "" for k in keys if k not in e},
                     "$pull": {"payment_allocations": {"payment_id": payment.payment_id}}})
            raise HTTPException(status_code=409, detail=taken_msg)

    # Update onboarding record if exists. Only flag as fully paid when the whole
    # admission total was collected (partial collections leave a balance due).
    await db.onboarding.update_many(
        {"student_id": student_id},
        {"$set": {
            "admission_fee_paid": not is_partial,
            "admission_fee_receipt": receipt_number,
            "admission_fee_payment_id": payment.payment_id,
            "admission_payment_status": "partial" if is_partial else "paid",
            "admission_payment_error": None,
        }, "$inc": {"admission_payment_attempts": 1}}
    )

    await refresh_overdue_for_student(student_id)
    await create_audit_log("fee_payment", payment.payment_id, "admission_payment", {
        "student_id": student_id, "amount": collect_total, "method": payment_method,
        "partial": is_partial,
    }, user)

    pay_dict.pop("_id", None)
    balance_due = round(total_amount - collect_total, 2)
    if is_partial:
        msg = (f"Partial admission payment of Rs.{collect_total:,.2f} recorded. "
               f"Rs.{balance_due:,.2f} still due. Receipt: {receipt_number}")
    else:
        msg = f"Admission fee of Rs.{collect_total:,.2f} recorded. Receipt: {receipt_number}"
    return {
        "payment": pay_dict,
        "receipt_number": receipt_number,
        "amount": collect_total,
        "total_due": total_amount,
        "balance_due": balance_due,
        "is_partial": is_partial,
        "entries_paid": len(covered_entries),
        "message": msg,
    }


# ─── Monthly tuition generation ───────────────────────────────────────────────

@router.post("/fees/generate-monthly")
async def generate_monthly_fees(request: Request):
    """
    Generate monthly tuition entries for all active students for a given month.
    Meant to be run at the start of each month (or as a scheduled job).
    Idempotent — will not duplicate entries.
    """
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    body = await request.json()

    month_str = body.get("month")  # "2025-05"
    academic_year = body.get("academic_year", current_academic_year())

    if not month_str:
        now = datetime.now()
        month_str = f"{now.year}-{str(now.month).zfill(2)}"

    students = await db.students.find({"is_active": True}, {"_id": 0}).to_list(5000)
    created = 0
    skipped = 0

    yr, mn = month_str.split("-")
    month_names = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
                   "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    desc = f"Tuition — {month_names[int(mn)]} {yr}"

    # Batch pre-fetch to eliminate per-student round-trips.
    # 1) All fee configs for the year, keyed by (class, stream).
    cfgs_cursor = db.fee_component_configs.find(
        {"academic_year": academic_year, "is_active": True}, {"_id": 0}
    )
    cfg_by_class_stream: dict = {}
    async for cfg in cfgs_cursor:
        cfg_by_class_stream[(cfg.get("class_name"), cfg.get("stream"))] = cfg

    def lookup_cfg(class_name: str, stream: Optional[str]):
        # Prefer stream-specific, fall back to no-stream config.
        return cfg_by_class_stream.get((class_name, stream)) or cfg_by_class_stream.get((class_name, None))

    # 2) Existing monthly ledger entries (tuition / e-learning) for this month, in a single query.
    student_ids = [s["student_id"] for s in students]
    existing_ids: set = set()
    existing_elearning_ids: set = set()
    if student_ids:
        async for row in db.student_ledger.find(
            {
                "student_id": {"$in": student_ids},
                "fee_component": {"$in": ["tuition", "e_learning"]},
                "month": month_str,
                "academic_year": academic_year,
            },
            {"_id": 0, "student_id": 1, "fee_component": 1},
        ):
            (existing_elearning_ids if row["fee_component"] == "e_learning" else existing_ids).add(row["student_id"])

    for student in students:
        cfg = lookup_cfg(student["class_name"], student.get("stream"))

        # E-Learning is its own monthly component; generate it independently of tuition.
        e_learning = (cfg or {}).get("e_learning_fee", 0)
        if e_learning > 0 and student["student_id"] not in existing_elearning_ids:
            due_day_el = cfg.get("due_day", 10)
            el_entry = StudentLedgerEntry(
                student_id=student["student_id"],
                admission_number=student.get("admission_number", ""),
                class_name=student["class_name"],
                stream=student.get("stream"),
                academic_year=academic_year,
                fee_component="e_learning",
                fee_type="monthly",
                description=f"E-Learning — {month_names[int(mn)]} {yr}",
                month=month_str,
                gross_amount=e_learning,
                net_amount=e_learning,
                due_date=f"{yr}-{mn}-{str(due_day_el).zfill(2)}",
                status="pending",
            )
            d = el_entry.model_dump()
            d["created_at"] = d["created_at"].isoformat()
            await db.student_ledger.insert_one(d)

        if student["student_id"] in existing_ids:
            skipped += 1
            continue

        if not cfg or not cfg.get("monthly_tuition", 0):
            skipped += 1
            continue

        is_sibling = student.get("is_sibling", False)
        tuition = cfg["monthly_tuition"]
        disc_amt = cfg.get("sibling_tuition_discount_amount", 0) if is_sibling else 0
        disc_amt = min(disc_amt, tuition)  # Don't discount more than tuition
        sib_reason = f"Sibling discount (Rs.{disc_amt})" if disc_amt > 0 else None
        # the student's standing discount (Apply Discount) carries on until an admin removes it
        standing = (student.get("fee_discounts") or {}).get("tuition") or {}
        extra = min(float(standing.get("amount", 0) or 0), tuition - disc_amt) if standing else 0
        if extra > 0:
            disc_amt = round(disc_amt + extra, 2)
            sib_reason = f"{sib_reason} + {standing.get('reason')}" if sib_reason else (standing.get("reason") or "Discount")
        net = tuition - disc_amt
        due_day = cfg.get("due_day", 10)
        due_date = f"{yr}-{mn}-{str(due_day).zfill(2)}"

        entry = StudentLedgerEntry(
            student_id=student["student_id"],
            admission_number=student.get("admission_number", ""),
            class_name=student["class_name"],
            stream=student.get("stream"),
            academic_year=academic_year,
            fee_component="tuition",
            fee_type="monthly",
            description=(f"Tuition + E-Learning — {month_names[int(mn)]} {yr}" if (cfg or {}).get("monthly_fee_combined") else desc),
            month=month_str,
            gross_amount=tuition,
            concession_amount=disc_amt,
            concession_reason=sib_reason,
            net_amount=net,
            due_date=due_date,
            status="pending",
        )
        d = entry.model_dump()
        d["created_at"] = d["created_at"].isoformat()
        await db.student_ledger.insert_one(d)
        created += 1

    return {
        "message": f"Generated tuition entries for {month_str}",
        "created": created,
        "skipped": skipped,
        "month": month_str,
    }


# ─── Pay endpoint ──────────────────────────────────────────────────────────────

@router.post("/fees/pay")
async def pay_fee(request: Request):
    """
    Record a fee payment against specific ledger entry IDs or the next pending month.

    Rules:
    - Must pay oldest overdue/pending first (no skip).
    - Multi-entry payment is full-only (must clear each entry).
    - A payment may be PARTIAL (pass `amount` <= the total due) only across non-monthly fees. Monthly fees (tuition,
      e-learning) must be paid in full: an amount that would leave one part-paid is refused with a 400 and nothing
      is recorded. Older fees that were already part-paid stay collectable.
    """
    user = await get_current_user(request)
    body = await request.json()

    student_id = body.get("student_id")
    payment_method = body.get("payment_method", "cash")
    transaction_id = body.get("transaction_id")
    remarks = body.get("remarks")
    ledger_ids = body.get("ledger_ids")  # optional list of specific entry IDs
    # Partial payment — only valid when ledger_ids contains exactly one entry.
    partial_amount = body.get("amount")
    # Optional back-dated payment date (admin or accountant). Must not be in the future.
    custom_payment_date = body.get("payment_date")
    # Split payments: { "cash": 1500, "online": 500 } — sums must equal total
    split_payments = body.get("split_payments")

    # Auth
    if user["role"] == UserRole.PARENT:
        children = await db.students.find(
            {"$or": [{"parent_email": user["email"]}, {"parent_id": user["user_id"]}], "is_active": True},
            {"_id": 0, "student_id": 1}
        ).to_list(20)
        if student_id not in {c["student_id"] for c in children}:
            raise HTTPException(status_code=403, detail="Not authorized.")
    elif user["role"] not in [UserRole.ADMIN, UserRole.ACCOUNTANT]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    student = await db.students.find_one({"student_id": student_id}, {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    await refresh_overdue_for_student(student_id)

    # Collectable = anything not fully paid: pending, overdue, OR partially_paid.
    # A partial remainder still owes a balance and must be collectable — otherwise
    # "collect all dues" can never zero out a student who has a partial remainder,
    # which the fee summary still counts as outstanding.
    payable_statuses = ["pending", "overdue", "partially_paid"]
    if ledger_ids:
        entries_to_pay = await db.student_ledger.find({
            "student_id": student_id,
            "ledger_id": {"$in": ledger_ids},
            "status": {"$in": payable_statuses}
        }, {"_id": 0}).sort("due_date", 1).to_list(100)
        if len(entries_to_pay) != len(ledger_ids):
            raise HTTPException(status_code=400, detail="Some ledger entries not found or already paid")
    else:
        # Default: pay the next pending tuition entry
        entries_to_pay = await db.student_ledger.find({
            "student_id": student_id,
            "fee_component": "tuition",
            "status": {"$in": payable_statuses}
        }, {"_id": 0}).sort("due_date", 1).limit(1).to_list(1)

    if not entries_to_pay:
        raise HTTPException(status_code=400, detail="No pending fees to pay")

    # Closed/archived sessions remain editable for fee collection — pending dues
    # can always be settled regardless of session status.

    # Per-entry payable = remaining_balance if set, else fall back to net_amount
    # (older rows created before the partial-payment fields existed).
    def _entry_remaining(e):
        rb = e.get("remaining_balance")
        return float(rb) if rb is not None and rb > 0 else float(e.get("net_amount", 0))

    # Compute how much of this payment applies to each selected entry.
    # A partial `amount` is spread across the selected entries oldest-first:
    # the earliest dues are covered in full and the boundary entry is left
    # partially paid. Omit `amount` to pay every selected entry in full. This
    # works whether one fee or several are selected.
    total_due = round(sum(_entry_remaining(e) for e in entries_to_pay), 2)
    is_partial = False
    per_entry_paid = {}  # ledger_id -> amount paid in THIS payment
    if partial_amount is not None:
        try:
            partial_amount = round(float(partial_amount), 2)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid amount")
        if partial_amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be greater than 0")
        if partial_amount > total_due + 0.01:
            raise HTTPException(status_code=400,
                detail=f"Amount Rs.{partial_amount:,.2f} exceeds total due Rs.{total_due:,.2f}.")
        remaining_to_apply = partial_amount
        for e in entries_to_pay:  # already sorted oldest-first by due_date
            if remaining_to_apply <= 0.005:
                break
            rem = _entry_remaining(e)
            if rem <= 0:
                continue
            pay_here = round(min(remaining_to_apply, rem), 2)
            per_entry_paid[e["ledger_id"]] = pay_here
            remaining_to_apply = round(remaining_to_apply - pay_here, 2)
        for e in entries_to_pay:
            err = _monthly_part_payment_error(e, per_entry_paid.get(e["ledger_id"], 0), _entry_remaining(e))
            if err:
                raise err
        total = partial_amount
        is_partial = partial_amount < total_due - 0.01
    else:
        # Full payment of every selected entry (using remaining_balance to
        # support entries already partially paid via earlier transactions).
        for e in entries_to_pay:
            per_entry_paid[e["ledger_id"]] = round(_entry_remaining(e), 2)
        total = round(sum(per_entry_paid.values()), 2)

    # Only the entries this payment actually touched go on the receipt/record.
    covered_entries = [e for e in entries_to_pay if per_entry_paid.get(e["ledger_id"], 0) > 0]
    receipt_number = await get_next_receipt_number()

    payment = FeePayment(
        student_id=student_id,
        installment_ids=[e["ledger_id"] for e in covered_entries],
        amount=total,
        payment_method=payment_method,
        transaction_id=transaction_id,
        collected_by=user["user_id"],
        remarks=remarks,
        academic_year=entries_to_pay[0].get("academic_year", ""),
    )
    pay_dict = payment.model_dump()
    pay_dict["receipt_number"] = receipt_number
    pay_dict["created_at"] = pay_dict["created_at"].isoformat()

    today_str = datetime.now().strftime("%Y-%m-%d")
    # Resolve payment date (back-date if admin/accountant explicitly set one)
    paid_date = today_str
    if custom_payment_date and user["role"] in (UserRole.ADMIN, UserRole.ACCOUNTANT):
        try:
            d = datetime.strptime(custom_payment_date, "%Y-%m-%d").date()
            if d <= datetime.now().date():
                paid_date = custom_payment_date
                pay_dict["payment_date"] = custom_payment_date
        except ValueError:
            pass

    # Attach split payment breakdown if provided
    if split_payments and isinstance(split_payments, dict):
        try:
            split_total = round(sum(float(v) for v in split_payments.values()), 2)
            if abs(split_total - total) < 0.01:
                pay_dict["split_payments"] = {k: float(v) for k, v in split_payments.items() if float(v) > 0}
            else:
                raise HTTPException(status_code=400, detail=f"Split payment total ({split_total}) does not match fee total ({total})")
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid split_payments format")

    # Per-entry ledger update: increment amount_paid, recompute remaining,
    # flip status to 'partially_paid' or 'paid' accordingly.
    ledger_updates = []
    for entry in covered_entries:
        paid_now = per_entry_paid[entry["ledger_id"]]
        prev_paid = float(entry.get("amount_paid") or 0)
        new_paid = round(prev_paid + paid_now, 2)
        new_remaining = round(float(entry.get("net_amount", 0)) - new_paid, 2)
        if new_remaining < 0.005:
            new_status = "paid"
            new_remaining = 0
            set_doc = {
                "status": new_status,
                "amount_paid": new_paid,
                "remaining_balance": 0,
                "paid_date": paid_date,
                "payment_id": payment.payment_id,
                "receipt_number": receipt_number,
            }
        else:
            # Per the school's preference, partials stay 'pending' (the
            # overdue sweep will flip them to 'overdue' once past due_date).
            # Only amount_paid + remaining_balance reflect the partial.
            today_iso = datetime.now().strftime("%Y-%m-%d")
            past_due = entry.get("due_date") and entry["due_date"] < today_iso
            new_status = "overdue" if past_due else "pending"
            set_doc = {
                "status": new_status,
                "amount_paid": new_paid,
                "remaining_balance": new_remaining,
                # Stamp the latest payment so admin can preview the partial
                # receipt from the ledger row.
                "paid_date": paid_date,
                "payment_id": payment.payment_id,
                "receipt_number": receipt_number,
            }
        ledger_updates.append(UpdateOne(
            {"ledger_id": entry["ledger_id"]},
            {
                "$set": set_doc,
                "$push": {"payment_allocations": {"payment_id": payment.payment_id, "amount": paid_now}},
            },
        ))

    try:
        async with await mongo_client.start_session() as session:
            async with session.start_transaction():
                await db.fee_payments.insert_one(pay_dict, session=session)
                await db.student_ledger.bulk_write(ledger_updates, session=session)
    except DuplicateKeyError:
        raise await _duplicate_transaction_error_for(transaction_id)
    except Exception:
        # Replica set not available (standalone dev instance) — fall back to non-atomic
        try:
            await db.fee_payments.insert_one(pay_dict)
        except DuplicateKeyError:
            raise await _duplicate_transaction_error_for(transaction_id)
        await db.student_ledger.bulk_write(ledger_updates)

    await refresh_overdue_for_student(student_id)
    await _sync_admission_payment_status(student_id)
    await create_audit_log("fee_payment", payment.payment_id, "pay", {
        "student_id": student_id, "amount": total, "method": payment_method
    }, user)

    pay_dict.pop("_id", None)
    msg = f"Payment of Rs.{total:,.2f} recorded. Receipt: {receipt_number}"
    if is_partial:
        # Balance still owed across the entries that were selected for this payment.
        new_remaining = round(total_due - total, 2)
        if new_remaining < 0: new_remaining = 0
        msg = (f"Partial payment of Rs.{total:,.2f} recorded. "
               f"Rs.{new_remaining:,.2f} still due. Receipt: {receipt_number}")
    return {
        "payment": pay_dict,
        "receipt_number": receipt_number,
        "amount": total,
        "entries_paid": len(covered_entries),
        "is_partial": is_partial,
        "message": msg,
    }


# ─── Reverse a payment (admin only; no money is refunded by the system) ───────────────────────────────

def _payment_shares(payment: dict, entries: list) -> dict:
    """How much of `payment` went to each ledger entry, from the entries' `payment_allocations`. Older payments that
    pre-date the allocation record are only reversed when the split is unambiguous."""
    pid = payment["payment_id"]
    shares = {}
    for e in entries:
        for a in e.get("payment_allocations") or []:
            if a.get("payment_id") == pid:
                shares[e["ledger_id"]] = round(shares.get(e["ledger_id"], 0) + float(a.get("amount") or 0), 2)
    total = round(float(payment.get("amount") or 0) - float(payment.get("reversed_amount") or 0), 2)
    if shares and abs(sum(shares.values()) - total) < 0.02:
        return shares
    if not shares and len(entries) == 1:
        return {entries[0]["ledger_id"]: total}
    if not shares and abs(sum(float(e.get("net_amount") or 0) for e in entries) - total) < 0.02 and all(e.get("status") == "paid" for e in entries):
        return {e["ledger_id"]: round(float(e.get("net_amount") or 0), 2) for e in entries}
    raise HTTPException(status_code=409, detail="This payment's split across fees was not recorded, so it cannot be reversed automatically. "
                                                 "Please contact support.")


@router.post("/fees/payments/{payment_id}/reverse")
async def reverse_payment(payment_id: str, request: Request):
    """Undo a payment: its fees go back to unpaid, and the books get a matching negative entry. ADMIN ONLY. A payment
    that covered several fees can be undone ONE FEE AT A TIME (send `ledger_ids`, the fees to take back); without
    `ledger_ids` every fee still standing on it is reversed. The receipt is marked reversed once nothing is left on it.
    The system refunds nothing - if money has to go back to the student, the school hands it over itself (for example
    in cash)."""
    user = await require_roles(UserRole.ADMIN)(request)
    body = await request.json()
    reason = str(body.get("reason") or "").strip()
    if len(reason) < 3:
        raise HTTPException(status_code=400, detail="Please give a reason for reversing this payment.")

    payment = await db.fee_payments.find_one({"payment_id": payment_id}, {"_id": 0})
    if not payment:
        raise HTTPException(status_code=404, detail="Payment not found")
    if payment.get("reversed"):
        raise HTTPException(status_code=409, detail="This payment has already been reversed.")
    if payment.get("reversal_of") or float(payment.get("amount") or 0) <= 0:
        raise HTTPException(status_code=400, detail="This record is a reversal; it cannot be reversed again.")

    entries = await db.student_ledger.find({"ledger_id": {"$in": payment.get("installment_ids") or []}}, {"_id": 0}).to_list(500)
    if not entries:
        raise HTTPException(status_code=409, detail="The fees this payment covered no longer exist, so it cannot be reversed.")
    shares = _payment_shares(payment, entries)
    standing = {k: v for k, v in shares.items() if v > 0}
    wanted = body.get("ledger_ids") or ([body["ledger_id"]] if body.get("ledger_id") else None)
    if wanted:
        wanted = set(str(w) for w in wanted)
        if not wanted <= set(payment.get("installment_ids") or []):
            raise HTTPException(status_code=400, detail="One of those fees is not part of this payment.")
        shares = {k: v for k, v in standing.items() if k in wanted}
        if not shares:
            raise HTTPException(status_code=409, detail="That fee has already been reversed.")
    else:
        shares = standing
    reversing_all = set(shares) == set(standing)
    reversed_total = round(sum(shares.values()), 2)
    reversed_ids = list(shares)

    today_iso = datetime.now().strftime("%Y-%m-%d")
    now_iso = datetime.now(timezone.utc).isoformat()
    ledger_ops = []
    for e in entries:
        take = shares.get(e["ledger_id"], 0)
        if take <= 0:
            continue
        new_paid = max(0.0, round(float(e.get("amount_paid") or 0) - take, 2))
        remaining = round(float(e.get("net_amount") or 0) - new_paid, 2)
        past_due = bool(e.get("due_date")) and e["due_date"] < today_iso
        left_allocs = [a for a in (e.get("payment_allocations") or []) if a.get("payment_id") != payment_id]
        last = left_allocs[-1]["payment_id"] if left_allocs else None
        prev = await db.fee_payments.find_one({"payment_id": last}, {"_id": 0, "receipt_number": 1, "payment_date": 1}) if last else None
        ledger_ops.append(UpdateOne(
            {"ledger_id": e["ledger_id"]},
            {"$set": {"status": "overdue" if past_due else "pending", "amount_paid": new_paid,
                      "remaining_balance": remaining if new_paid > 0.005 else float(e.get("net_amount") or 0),
                      "paid_date": (prev or {}).get("payment_date"), "payment_id": last,
                      "receipt_number": (prev or {}).get("receipt_number")},
             "$pull": {"payment_allocations": {"payment_id": payment_id}}}))

    # Every reversal of a receipt gets its own reference: REV-<receipt>-01, -02, -03 ... The receipt number is unique in the
    # database, so a second reversal of the same receipt used to collide with the first and fail. The counter is atomic (two
    # simultaneous reversals cannot get the same number) and starts after any reversals that already exist.
    _seq_key = f"rev_seq_{payment_id}"
    _existing = await db.fee_payments.count_documents({"reversal_of": payment_id})
    await db.counters.update_one({"_id": _seq_key}, {"$max": {"seq": _existing}}, upsert=True)
    _ctr = await db.counters.find_one_and_update({"_id": _seq_key}, {"$inc": {"seq": 1}}, return_document=True)
    reversal_receipt = f"REV-{payment.get('receipt_number') or payment_id}-{int(_ctr['seq']):02d}"

    reversal = {
        "payment_id": f"rev_{uuid.uuid4().hex[:12]}",
        "student_id": payment["student_id"],
        "installment_ids": reversed_ids,
        "amount": -reversed_total,
        "payment_date": today_iso,
        "payment_method": payment.get("payment_method", "cash"),
        "transaction_id": None,
        "receipt_number": reversal_receipt,
        "collected_by": user["user_id"],
        "remarks": f"Reversal of {payment.get('receipt_number') or payment_id}: {reason}",
        "academic_year": payment.get("academic_year", ""),
        "reversal_of": payment_id,
        "created_at": now_iso,
    }
    if payment.get("split_payments"):
        ratio = reversed_total / float(payment["amount"]) if float(payment["amount"]) else 1
        reversal["split_payments"] = {k: -round(float(v) * ratio, 2) for k, v in payment["split_payments"].items()}
    if reversing_all:
        # nothing is left standing on this receipt: it is reversed
        mark = {"$set": {"reversed": True, "reversed_at": now_iso, "reversed_by": user["user_id"], "reversal_reason": reason,
                         "reversal_payment_id": reversal["payment_id"],
                         "reversed_amount": round(float(payment.get("reversed_amount") or 0) + reversed_total, 2)},
                "$addToSet": {"reversed_ledger_ids": {"$each": reversed_ids}}}
    else:
        # only some fees taken back: the receipt stays valid for the rest
        mark = {"$set": {"reversed_amount": round(float(payment.get("reversed_amount") or 0) + reversed_total, 2),
                         "last_part_reversal_at": now_iso, "last_part_reversal_reason": reason},
                "$addToSet": {"reversed_ledger_ids": {"$each": reversed_ids}}}

    try:
        async with await mongo_client.start_session() as session:
            async with session.start_transaction():
                await db.fee_payments.insert_one(dict(reversal), session=session)
                await db.fee_payments.update_one({"payment_id": payment_id}, mark, session=session)
                if ledger_ops:
                    await db.student_ledger.bulk_write(ledger_ops, session=session)
    except Exception:
        # Replica set not available (standalone dev instance) - fall back to non-atomic
        await db.fee_payments.insert_one(dict(reversal))
        await db.fee_payments.update_one({"payment_id": payment_id}, mark)
        if ledger_ops:
            await db.student_ledger.bulk_write(ledger_ops)

    await refresh_overdue_for_student(payment["student_id"])
    await create_audit_log("fee_payment", payment_id, "reverse", {
        "student_id": payment["student_id"], "amount": reversed_total, "receipt": payment.get("receipt_number"),
        "method": payment.get("payment_method"), "reason": reason, "fees_restored": len(ledger_ops),
        "ledger_ids": reversed_ids, "whole_payment": reversing_all,
    }, user)
    return {
        "message": f"Rs.{reversed_total:,.2f} of receipt {payment.get('receipt_number')} reversed"
                   f"{'' if reversing_all else ' (the rest of the receipt stays paid)'}. "
                   f"{len(ledger_ops)} fee(s) are unpaid again. No money is refunded by the system.",
        "fees_restored": len(ledger_ops), "amount": reversed_total, "reversal_payment_id": reversal["payment_id"],
        "whole_payment": reversing_all,
    }


# ─── Due Chart ────────────────────────────────────────────────────────────────

@router.get("/fees/due-chart")
async def get_due_chart(
    request: Request,
    class_name: Optional[str] = None,
    section: Optional[str] = None,
    search: Optional[str] = None,
    fee_component: Optional[str] = None,  # single-component legacy param
    month: Optional[str] = None,          # single-month legacy param (YYYY-MM)
    # Multi-select filter: comma-separated list of selections. Each selection
    # is either "<component>" or "<component>:YYYY-MM" for month-scoped
    # entries (currently used for per-month tuition). Multiple selections
    # are OR-combined in the ledger match.
    fee_selections: Optional[str] = None,
    academic_year: Optional[str] = None,  # e.g. "2025-2026"
):
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    academic_year = await enforce_session_scope(user, request, academic_year, admin_all_sessions=True)

    today = datetime.now().strftime("%Y-%m-%d")

    # 1. Bulk-mark all past-due pending entries as overdue in one query
    await db.student_ledger.update_many(
        {"status": "pending", "due_date": {"$lt": today}},
        {"$set": {"status": "overdue"}}
    )

    # 2. Fetch ALL active students first.
    student_query: dict = {"is_active": True}
    if class_name:
        student_query["class_name"] = class_name
    if section:
        student_query["section"] = section
    if academic_year:
        student_query["academic_year"] = academic_year

    students = await db.students.find(student_query, {
        "_id": 0, "student_id": 1, "first_name": 1, "last_name": 1,
        "class_name": 1, "section": 1, "stream": 1, "admission_number": 1, "fee_status": 1,
        "phone": 1, "academic_year": 1,
    }).to_list(5000)

    if not students:
        return []

    student_map = {s["student_id"]: s for s in students}
    all_student_ids = list(student_map.keys())

    # 3. Aggregate pending/overdue totals — scoped to this student set.
    ledger_match: dict = {"status": {"$in": ["pending", "overdue"]}, "student_id": {"$in": all_student_ids}}
    comps = [s.strip() for s in (fee_selections or "").split(",") if s.strip()]
    if fee_component and fee_component not in comps:
        comps.append(fee_component)
    if "tuition" in comps and "e_learning" not in comps:
        comps.append("e_learning")               # one 'Tuition + E-Learning' fee: older months were billed as two entries
    if len(comps) == 1:
        ledger_match["fee_component"] = comps[0]
    elif len(comps) > 1:
        ledger_match["fee_component"] = {"$in": comps}
    if month:
        ledger_match["due_date"] = {"$regex": f"^{month}-"}
    ledger_pipeline = [
        {"$match": ledger_match},
        {"$group": {
            "_id": "$student_id",
            "total_due": {"$sum": {
                "$cond": [
                    {"$gt": [{"$ifNull": ["$amount_paid", 0]}, 0]},
                    {"$ifNull": ["$remaining_balance", "$net_amount"]},
                    "$net_amount",
                ]
            }},
            "entries_pending": {"$sum": 1},
            "entries_overdue": {"$sum": {"$cond": [{"$eq": ["$status", "overdue"]}, 1, 0]}},
            "entries_partial": {"$sum": {
                "$cond": [{"$gt": [{"$ifNull": ["$amount_paid", 0]}, 0]}, 1, 0]
            }},
            "oldest_due": {"$min": "$due_date"},
        }},
    ]
    ledger_rows = await db.student_ledger.aggregate(ledger_pipeline).to_list(10000)
    ledger_map = {r["_id"]: r for r in ledger_rows}

    # 4. Payment summary: most recent timestamp + total paid.
    last_pay_rows = await db.fee_payments.aggregate([
        {"$match": {"student_id": {"$in": all_student_ids}}},
        {"$group": {
            "_id": "$student_id",
            "last_at": {"$max": "$created_at"},
            "total_paid": {"$sum": "$amount"},
        }},
    ]).to_list(10000)

    def _to_iso(v):
        if not v:
            return ""
        return v.isoformat() if hasattr(v, "isoformat") else str(v)

    last_payment_map = {r["_id"]: _to_iso(r["last_at"]) for r in last_pay_rows}
    total_paid_map   = {r["_id"]: round(r.get("total_paid") or 0, 2) for r in last_pay_rows}

    # 5. Build chart for every student. Students with no pending dues get
    # total_due=0 and still appear — they sort to the bottom naturally.
    due_chart = []
    for sid, s in student_map.items():
        row = ledger_map.get(sid, {})
        due_chart.append({
            "student_id":       sid,
            "admission_number": s.get("admission_number", ""),
            "name":             f"{s['first_name']} {s['last_name']}",
            "class_name":       s["class_name"],
            "section":          s["section"],
            "stream":           s.get("stream"),
            "academic_year":    s.get("academic_year", ""),
            "mobile":           s.get("phone", ""),
            "total_due":        round(row.get("total_due", 0), 2),
            "entries_pending":  row.get("entries_pending", 0),
            "entries_overdue":  row.get("entries_overdue", 0),
            "entries_partial":  row.get("entries_partial", 0),
            "fee_status":       s.get("fee_status", "pending"),
            "oldest_due":       row.get("oldest_due") or "",
            "last_payment_at":  last_payment_map.get(sid, ""),
            "total_paid":       total_paid_map.get(sid, 0),
        })

    # Sort: most recently paid first; students who never paid fall to the bottom.
    # Tiebreaker: highest pending amount.
    due_chart.sort(key=lambda x: x["total_due"], reverse=True)
    due_chart.sort(key=lambda x: x.get("last_payment_at") or "", reverse=True)

    # Server-side name / admission number search
    if search:
        sl = search.strip().lower()
        due_chart = [
            r for r in due_chart
            if sl in r["name"].lower() or sl in r.get("admission_number", "").lower()
        ]

    return due_chart


@router.get("/fees/sessions")
async def list_academic_sessions(request: Request):
    """
    Distinct academic_year values present in the ledger, newest first.
    Falls back to the current academic year if the ledger is empty.
    Feeds the Session filter dropdown (and similar selectors).
    """
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    years = await db.student_ledger.distinct("academic_year")
    cleaned = sorted({y for y in years if y}, reverse=True)
    if not cleaned:
        cleaned = [current_academic_year()]
    return cleaned


@router.get("/fees/due-fee-types")
async def get_due_fee_types(request: Request):
    """
    Distinct fee components and tuition months currently present in
    pending/overdue ledger entries. Feeds the Due Fees filter dropdown
    so the options are DB-driven, not hardcoded.
    """
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    pipeline = [
        {"$match": {"status": {"$in": ["pending", "overdue"]}}},
        {"$group": {
            "_id": "$fee_component",
            "months": {"$addToSet": {"$substr": ["$due_date", 0, 7]}},
        }},
    ]
    rows = await db.student_ledger.aggregate(pipeline).to_list(100)
    components = sorted([r["_id"] for r in rows if r["_id"]])
    tuition_months = sorted({
        m for r in rows if r["_id"] == "tuition" for m in (r.get("months") or []) if m
    })
    return {"components": components, "tuition_months": tuition_months}


@router.post("/fees/refresh-overdue")
async def refresh_all_overdue(request: Request):
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    today = datetime.now().strftime("%Y-%m-%d")

    # Bulk mark all past-due pending entries as overdue
    result = await db.student_ledger.update_many(
        {"status": "pending", "due_date": {"$lt": today}},
        {"$set": {"status": "overdue"}}
    )

    # Bulk-update student fee_status based on ledger state
    overdue_sids = await db.student_ledger.distinct("student_id", {"status": "overdue"})
    if overdue_sids:
        await db.students.update_many(
            {"student_id": {"$in": overdue_sids}, "is_active": True},
            {"$set": {"fee_status": "overdue", "app_locked": True}}
        )

    pending_only_sids = await db.student_ledger.distinct(
        "student_id",
        {"status": "pending", "student_id": {"$nin": overdue_sids}}
    )
    if pending_only_sids:
        await db.students.update_many(
            {"student_id": {"$in": pending_only_sids}, "is_active": True},
            {"$set": {"fee_status": "pending", "app_locked": False}}
        )

    return {
        "message": f"Overdue refresh complete. {result.modified_count} entries marked overdue.",
        "entries_marked_overdue": result.modified_count,
    }


# ─── Concessions ──────────────────────────────────────────────────────────────

@router.post("/fees/concession")
async def apply_concession(request: Request):
    # An admin, or an accountant whose "give discounts" switch an admin has turned on (the audit trail records who did).
    user = await require_discount_access(request)
    body = await request.json()

    student_id = body.get("student_id")
    reason = body.get("reason", "Scholarship/Concession")
    # One amount per fee head: {"discounts": [{"fee_component": "tuition", "amount": 200}, {"fee_component": "admission", "amount": 1000}]}.
    # (The older single "concession_amount" still works and means the monthly fee.)
    discounts = _parse_head_discounts(body.get("discounts"), body.get("concession_amount"))
    category = await _require_active_category(body.get("category_id"))

    student = await db.students.find_one({"student_id": student_id}, {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    updated = await apply_head_discounts(student_id, discounts, reason, category, user)
    return {"message": "Discount applied", "entries_updated": updated}


def _sibling_part_of(e) -> float:
    c = float(e.get("concession_amount", 0) or 0)
    return c if ("sibling" in (e.get("concession_reason") or "").lower() and c > 0) else 0.0


def _parse_head_discounts(items, single_amount=None) -> dict:
    """{fee_component: rupees} from the request: a list of {fee_component, amount}, or the old single amount (monthly fee)."""
    out = {}
    if items:
        if not isinstance(items, list):
            raise HTTPException(status_code=400, detail="Discounts must be a list of fee heads with amounts.")
        for it in items:
            comp = str((it or {}).get("fee_component") or "").strip()
            try:
                amt = round(float((it or {}).get("amount", 0) or 0), 2)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="Enter each discount as an amount in rupees.")
            if amt < 0:
                raise HTTPException(status_code=400, detail="A discount cannot be negative.")
            if comp and amt > 0:
                out[comp] = amt
    elif single_amount is not None:
        try:
            amt = round(float(single_amount), 2)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Enter the discount as an amount in rupees.")
        if amt > 0:
            out["tuition"] = amt
    if not out:
        raise HTTPException(status_code=400, detail="Enter a discount amount greater than 0 for at least one fee.")
    return out


async def apply_concession_to_student(student_id, amount, reason, category, user, components=None, strict=True) -> int:
    """Discount of `amount` on the monthly fee (or on the given fee heads); see `apply_head_discounts`."""
    return await apply_head_discounts(student_id, {c: amount for c in (components or ["tuition"])}, reason, category, user, strict)


async def apply_head_discounts(student_id, discounts: dict, reason, category, user, strict=True) -> int:
    """Take a fixed rupee amount off a fee head: `discounts` is {fee_component: rupees}. For a monthly head (tuition,
    e-learning) the SAME amount comes off EVERY unpaid month (e.g. Rs.200 off each month's fee) and is remembered on the
    student, so months added later in the session get it too; for a one-time or yearly head (registration, admission,
    annual charge, lab, ...) it comes off that fee once. Each fee only goes down to zero, paid fees are never touched, a
    sibling discount is kept (the amount comes off what is left) and an earlier admin discount on the same head is
    replaced. The discount stays until an admin removes it (`remove_student_discount`). The caller has already checked
    the role and the category. `strict` rejects an amount above the fee, otherwise it is capped. Returns the number of
    entries changed."""
    ops = []
    now_iso = datetime.now(timezone.utc).isoformat()
    remembered = {}
    for comp, amount in discounts.items():
        # also revisit fees an earlier discount reduced to zero (marked waived by it), so a smaller discount restores them
        q = {"student_id": student_id, "fee_component": comp,
             "$or": [{"status": {"$in": ["pending", "overdue"]}}, {"status": "waived", "concession_waived": True}]}
        pending = await db.student_ledger.find(q, {"_id": 0}).to_list(500)
        if not pending:
            if strict:
                raise HTTPException(status_code=400, detail=f"There is no unpaid {_COMPONENT_LABELS.get(comp, comp)} to discount.")
            continue
        biggest = max(float(e["gross_amount"]) - _sibling_part_of(e) for e in pending)
        if strict and amount > biggest + 0.001:
            raise HTTPException(status_code=400, detail=f"The {_COMPONENT_LABELS.get(comp, comp)} discount (Rs.{amount:,.2f}) is more than the fee (Rs.{biggest:,.2f}).")
        for entry in pending:
            gross = float(entry["gross_amount"])
            sib = _sibling_part_of(entry)
            take = round(min(amount, gross - sib), 2)
            total_conc = round(sib + take, 2)
            existing_reason = entry.get("concession_reason") or ""
            combined_reason = (f"{existing_reason} + {reason}" if sib and take else existing_reason if sib else reason) if (sib or take) else ""
            new_net = max(0, gross - total_conc + float(entry.get("late_fee_applied", 0) or 0))
            # A fee discounted down to nothing (and not part-paid) is settled by the discount: mark it waived rather than
            # leaving a Rs.0 fee overdue. A later, smaller discount puts it back to pending.
            fully_waived = new_net <= 0 and float(entry.get("amount_paid", 0) or 0) <= 0
            status_set = {}
            if fully_waived:
                status_set = {"status": "waived", "concession_waived": True}
            elif entry.get("concession_waived"):
                status_set = {"status": "pending", "concession_waived": False}
            ops.append(UpdateOne(
                {"ledger_id": entry["ledger_id"]},
                {"$set": {
                    **status_set,
                    "concession_amount": total_conc,
                    "concession_reason": combined_reason,
                    "net_amount": new_net,
                    # keep the balance in step with the new net, otherwise reports overstate what is owed until the
                    # student's ledger is next opened
                    "remaining_balance": round(max(new_net - float(entry.get("amount_paid", 0) or 0), 0), 2),
                    "concession_applied_at": now_iso,
                    "concession_category": category["name"] if take else entry.get("concession_category"),
                    "concession_category_id": category["category_id"] if take else entry.get("concession_category_id"),
                    "concession_category_sibling": bool(category.get("counts_as_sibling")) if take else entry.get("concession_category_sibling", False),
                }}
            ))
        remembered[comp] = amount
    if ops:
        await db.student_ledger.bulk_write(ops)
    updated = len(ops)

    # remembered on the student so monthly fees created later in the session get the discount as well
    if remembered:
        await db.students.update_one({"student_id": student_id}, {"$set": {
            f"fee_discounts.{c}": {"amount": a, "reason": reason, "category_id": category["category_id"], "category_name": category["name"],
                                   "counts_as_sibling": bool(category.get("counts_as_sibling")), "applied_at": now_iso}
            for c, a in remembered.items()}})

    await create_audit_log("concession", student_id, "apply_concession", {
        "discounts": remembered, "reason": reason, "entries": updated,
        "category": category["name"], "category_id": category["category_id"],
    }, user)
    return updated


@router.delete("/fees/concession/{student_id}")
async def remove_student_discount(student_id: str, request: Request, fee_component: Optional[str] = None):
    """Remove the student's admin discount (on one fee head with ?fee_component=, otherwise on every head): each UNPAID
    fee goes back to its full amount (a sibling discount stays); fees already paid are left exactly as they were."""
    user = await require_discount_access(request)
    student = await db.students.find_one({"student_id": student_id}, {"_id": 0, "student_id": 1})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    q = {"student_id": student_id, "$or": [{"status": {"$in": ["pending", "overdue"]}}, {"status": "waived", "concession_waived": True}]}
    if fee_component:
        q["fee_component"] = fee_component
    today = datetime.now().strftime("%Y-%m-%d")
    ops = []
    for e in await db.student_ledger.find(q, {"_id": 0}).to_list(500):
        sib = _sibling_part_of(e)
        if float(e.get("concession_amount", 0) or 0) - sib <= 0.001 and not e.get("concession_waived"):
            continue    # nothing of an admin discount on this month
        gross = float(e["gross_amount"])
        new_net = max(0, gross - sib + float(e.get("late_fee_applied", 0) or 0))
        was_due = e.get("status") == "overdue" or bool(e.get("concession_waived") and e.get("due_date") and str(e["due_date"])[:10] < today)
        ops.append(UpdateOne({"ledger_id": e["ledger_id"]}, {"$set": {
            "concession_amount": sib, "concession_reason": (e.get("concession_reason") if sib else ""),
            "net_amount": new_net, "remaining_balance": round(max(new_net - float(e.get("amount_paid", 0) or 0), 0), 2),
            "status": "overdue" if was_due else "pending", "concession_waived": False,
            **({} if sib else {"concession_category": None, "concession_category_id": None, "concession_category_sibling": False}),
        }}))
    if ops:
        await db.student_ledger.bulk_write(ops)
    await db.students.update_one({"student_id": student_id}, {"$unset": {(f"fee_discounts.{fee_component}" if fee_component else "fee_discounts"): ""}})
    await create_audit_log("concession", student_id, "remove_concession", {"entries": len(ops), "fee_component": fee_component}, user)
    return {"message": "Discount removed", "entries_updated": len(ops)}


_DEFAULT_DISCOUNT_CATEGORIES = [
    {"name": "Staff Ward", "counts_as_sibling": False},
    {"name": "Sibling",    "counts_as_sibling": True},    # a manual sibling concession is reported with the sibling discounts
    {"name": "Merit",      "counts_as_sibling": False},
    {"name": "Other",      "counts_as_sibling": False},
]


async def _ensure_default_categories():
    """First use only: seed the starting categories. They are ordinary rows afterwards (rename, disable, add more)."""
    if await db.discount_categories.count_documents({}) > 0:
        return
    for i, c in enumerate(_DEFAULT_DISCOUNT_CATEGORIES):
        await db.discount_categories.update_one(
            {"name_key": c["name"].lower()},
            {"$setOnInsert": {"category_id": f"dcat_{uuid.uuid4().hex[:10]}", "name": c["name"], "name_key": c["name"].lower(),
                              "counts_as_sibling": c["counts_as_sibling"], "active": True, "sort_order": i,
                              "created_at": datetime.now(timezone.utc).isoformat()}},
            upsert=True)


async def _require_active_category(category_id) -> dict:
    if not category_id:
        raise HTTPException(status_code=400, detail="Choose a discount category for this concession.")
    await _ensure_default_categories()
    cat = await db.discount_categories.find_one({"category_id": category_id}, {"_id": 0})
    if not cat:
        raise HTTPException(status_code=400, detail="Unknown discount category.")
    if not cat.get("active", True):
        raise HTTPException(status_code=400, detail=f"The discount category '{cat['name']}' is disabled.")
    return cat


@router.get("/fees/discount-categories")
async def list_discount_categories(request: Request, include_inactive: bool = False):
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    await _ensure_default_categories()
    q = {} if include_inactive else {"active": True}
    return await db.discount_categories.find(q, {"_id": 0, "name_key": 0}).sort("sort_order", 1).to_list(200)


@router.post("/fees/discount-categories")
async def create_discount_category(request: Request):
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    body = await request.json()
    name = (body.get("name") or "").strip()
    if not name or len(name) > 60:
        raise HTTPException(status_code=400, detail="Category name is required (up to 60 characters).")
    await _ensure_default_categories()
    if await db.discount_categories.find_one({"name_key": name.lower()}):
        raise HTTPException(status_code=409, detail=f"A discount category named '{name}' already exists.")
    last = await db.discount_categories.find({}, {"sort_order": 1}).sort("sort_order", -1).limit(1).to_list(1)
    cat = {"category_id": f"dcat_{uuid.uuid4().hex[:10]}", "name": name, "name_key": name.lower(),
           "counts_as_sibling": bool(body.get("counts_as_sibling", False)), "active": True,
           "sort_order": (last[0]["sort_order"] + 1) if last else 0, "created_at": datetime.now(timezone.utc).isoformat()}
    await db.discount_categories.insert_one(dict(cat))
    await create_audit_log("discount_category", cat["category_id"], "create", {"name": name}, user)
    cat.pop("_id", None); cat.pop("name_key", None)
    return cat


@router.put("/fees/discount-categories/{category_id}")
async def update_discount_category(category_id: str, request: Request):
    """Rename or enable/disable a category. Fees already discounted keep the name they were given."""
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    body = await request.json()
    cat = await db.discount_categories.find_one({"category_id": category_id}, {"_id": 0})
    if not cat:
        raise HTTPException(status_code=404, detail="Discount category not found")
    upd = {}
    if "name" in body:
        name = (body.get("name") or "").strip()
        if not name or len(name) > 60:
            raise HTTPException(status_code=400, detail="Category name is required (up to 60 characters).")
        clash = await db.discount_categories.find_one({"name_key": name.lower(), "category_id": {"$ne": category_id}})
        if clash:
            raise HTTPException(status_code=409, detail=f"A discount category named '{name}' already exists.")
        upd["name"], upd["name_key"] = name, name.lower()
    if "active" in body:
        upd["active"] = bool(body["active"])
    if not upd:
        raise HTTPException(status_code=400, detail="Nothing to update.")
    await db.discount_categories.update_one({"category_id": category_id}, {"$set": upd})
    await create_audit_log("discount_category", category_id, "update", upd, user)
    out = await db.discount_categories.find_one({"category_id": category_id}, {"_id": 0, "name_key": 0})
    return out


@router.delete("/fees/discount-categories/{category_id}")
async def delete_discount_category(category_id: str, request: Request):
    """Remove a category from the dropdown. One that has already been given to a student's fees can't be deleted
    (the reports group by it) — switch it off instead, which hides it from the dropdown but keeps the history."""
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    cat = await db.discount_categories.find_one({"category_id": category_id}, {"_id": 0})
    if not cat:
        raise HTTPException(status_code=404, detail="Discount category not found")
    used = await db.student_ledger.count_documents({"concession_category_id": category_id})
    if used:
        raise HTTPException(
            status_code=409,
            detail=f"'{cat['name']}' is already given on {used} fee entries, so it can't be removed. Switch it off instead — it then disappears from the dropdown but the history stays.")
    await db.discount_categories.delete_one({"category_id": category_id})
    await create_audit_log("discount_category", category_id, "delete", {"name": cat["name"]}, user)
    return {"message": f"Category '{cat['name']}' removed"}


@router.get("/fees/concessions")
async def list_concessions(request: Request):
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    pipeline = [
        {"$match": {"concession_amount": {"$gt": 0}, "status": {"$in": ["pending", "overdue", "partially_paid", "paid"]}}},
        {"$group": {
            "_id": "$student_id",
            "total_concession": {"$sum": "$concession_amount"},
            "reason":           {"$first": "$concession_reason"},
            "entries":          {"$sum": 1},
            "categories":       {"$addToSet": "$concession_category"},
            "applied_at":       {"$max": "$concession_applied_at"},
        }},
    ]
    results = await db.student_ledger.aggregate(pipeline).to_list(1000)
    if not results:
        return []

    # Batch-fetch all students in one query
    student_ids = [r["_id"] for r in results]
    students = await db.students.find(
        {"student_id": {"$in": student_ids}},
        {"_id": 0, "student_id": 1, "first_name": 1, "last_name": 1,
         "class_name": 1, "section": 1, "admission_number": 1}
    ).to_list(1000)
    student_map = {s["student_id"]: s for s in students}

    out = []
    for r in results:
        s = student_map.get(r["_id"])
        if s:
            out.append({
                "student_id":       r["_id"],
                "student_name":     f"{s['first_name']} {s['last_name']}",
                "class_name":       s["class_name"],
                "section":          s["section"],
                "admission_number": s.get("admission_number", ""),
                "total_concession": r["total_concession"],
                "reason":           r["reason"],
                "entries":          r["entries"],
                # None for older discounts that were never given a category (nothing is invented for them)
                "category":         ", ".join(sorted(c for c in r.get("categories", []) if c)) or None,
                "applied_on":       (str(r["applied_at"])[:10] if r.get("applied_at") else None),
            })
    return out


from reportlab.pdfgen import canvas as _pdfcanvas

# ─── Fee receipt layout (two copies per A4: Office + Student) ─────────────────
# Mirrors the school's reference receipt: same field order, same wording, same
# table columns. Two copies are stamped side by side on one landscape A4 sheet — Office on
# the left, Student on the right — with a dashed cut line between them.

# The rupee glyph only exists in the TTF we register above; core Helvetica
# would draw a black box, so fall back to "Rs." when no TTF was found.
_RUPEE = "₹" if _PDF_FONT_REG != "Helvetica" else "Rs."

_SCHOOL_NAME = "Shemford Futuristic School Katwa"
_SCHOOL_ADDR = ["Tikarkhanji, Sudpur, Katwa, Purba Bardhaman, West",
                "Bengal, India, 713150"]
_SCHOOL_CALL = "Call : +91 8649844075 / +91 8649818465"

_W_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight",
           "Nine", "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen",
           "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_W_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy",
           "Eighty", "Ninety"]


def _words_under_100(n: int) -> str:
    if n < 20:
        return _W_ONES[n]
    return (_W_TENS[n // 10] + (" " + _W_ONES[n % 10] if n % 10 else "")).strip()


def _words_under_1000(n: int) -> str:
    if n < 100:
        return _words_under_100(n)
    head = _W_ONES[n // 100] + " Hundred"
    return (head + (" " + _words_under_100(n % 100) if n % 100 else "")).strip()


def _amount_in_words(amount) -> str:
    """Rupee amount to words on the Indian system (crore / lakh / thousand).

    1900 -> "One Thousand Nine Hundred Only"
    Paise are only spelled out when non-zero, matching the reference receipt.
    """
    try:
        amount = float(amount or 0)
    except (TypeError, ValueError):
        return "Zero Only"
    whole = int(amount)
    paise = int(round((amount - whole) * 100))
    if paise == 100:          # 12.999 -> 13.00, never "Hundred Paise"
        whole += 1
        paise = 0
    if whole == 0 and paise == 0:
        return "Zero Only"

    parts = []
    for div, label in ((10000000, "Crore"), (100000, "Lakh"), (1000, "Thousand")):
        if whole >= div:
            parts.append(f"{_words_under_1000(whole // div)} {label}")
            whole %= div
    if whole:
        parts.append(_words_under_1000(whole))

    words = " ".join(parts)
    if paise:
        words = f"{words} and {_words_under_100(paise)} Paise" if words else f"{_words_under_100(paise)} Paise"
    return f"{words} Only"


def _money(v) -> str:
    """Amount formatted the way the reference prints it: Rs.1900.00"""
    try:
        return f"{_RUPEE}{float(v or 0):,.2f}"
    except (TypeError, ValueError):
        return f"{_RUPEE}0.00"


def _payment_method_filter(value) -> dict:
    """Mongo condition for a report's Payment Method filter. 'POS' (the card-machine choice in the collect dialog, stored as
    pos_card / pos_upi / pos_all ...) matches every card-machine payment; any other value matches that exact stored method."""
    v = (value or "").strip()
    if v.lower() in ("pos", "pos_terminal"):
        return {"$regex": "^pos_", "$options": "i"}
    return {"$regex": f"^{re.escape(v)}$", "$options": "i"}


def _payment_mode_label(method) -> str:
    """Human label for a stored payment_method.

    POS collections store "pos_<mode>" (pos_all / pos_card / pos_upi), which
    would otherwise print as "Pos All" on a receipt a parent keeps.
    """
    m = (method or "").strip().lower()
    if not m:
        return "—"
    known = {
        "pos_all":       "POS (Card/UPI)",
        "pos_card":      "POS - Card",
        "pos_upi":       "POS - UPI",
        "pos_cash":      "POS - Cash",
        "bank_transfer": "Bank Transfer",
        "upi":           "UPI",
        "neft":          "NEFT",
        "rtgs":          "RTGS",
    }
    if m in known:
        return known[m]
    if m.startswith("pos_"):
        return "POS - " + m[4:].replace("_", " ").title()
    return m.replace("_", " ").title()


# Order in which fee heads that fall due on the same date are listed on a receipt.
_RECEIPT_FEE_ORDER = ["registration", "admission", "caution_deposit", "annual_charge", "activity_fee", "exam_fee",
                      "lab_fee", "ai_robotics_fee", "tuition", "e_learning", "upgradation"]


def _receipt_display_order(entries) -> list:
    """The fee entries of a receipt in due-date order (same-day fees in the fixed order above).

    DISPLAY ONLY: returns a new sorted list for printing. It is never used to allocate a payment or to
    change a ledger record, and the receipt amounts do not depend on the order.
    """
    def rank(e):
        comp = e.get("fee_component") or ""
        return _RECEIPT_FEE_ORDER.index(comp) if comp in _RECEIPT_FEE_ORDER else len(_RECEIPT_FEE_ORDER)

    return sorted(entries, key=lambda e: (str(e.get("due_date") or "9999-99-99")[:10], rank(e), str(e.get("month") or ""),
                                          str(e.get("description") or "")))



def _duplicate_transaction_error(transaction_id) -> HTTPException:
    """409 for a payment whose transaction/reference id was already recorded (unique index on fee_payments)."""
    return HTTPException(
        status_code=409,
        detail=f"Transaction / reference ID '{transaction_id}' is already recorded on another payment. "
               "No payment was created. Check the reference, or leave it blank for cash.",
    )


async def _duplicate_transaction_error_for(transaction_id) -> HTTPException:
    """The duplicate-reference 409, naming the receipt and student that already hold the reference so the person can see whether it
    was typed twice, or belongs to someone else. The refusal itself is unchanged."""
    owner = await db.fee_payments.find_one({"transaction_id": transaction_id}, {"_id": 0, "receipt_number": 1, "student_id": 1})
    who = ""
    if owner:
        st = await db.students.find_one({"student_id": owner.get("student_id")}, {"_id": 0, "first_name": 1, "last_name": 1, "admission_number": 1}) or {}
        name = f"{st.get('first_name', '')} {st.get('last_name', '')}".strip()
        who = f" (receipt {owner.get('receipt_number') or '-'}" + (f", {name} - {st.get('admission_number', '')}" if name else "") + ")"
    return HTTPException(
        status_code=409,
        detail=f"Transaction / reference ID '{transaction_id}' is already recorded on another payment{who}. "
               "No payment was created. Check the reference, or leave it blank for cash.")


@router.get("/fees/check-transaction")
async def check_transaction(request: Request, transaction_id: str = ""):
    """Is this transaction / reference ID already on a payment? Lets the admission screen warn BEFORE a student is created."""
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    tid = (transaction_id or "").strip()
    if not tid:
        return {"exists": False}
    owner = await db.fee_payments.find_one({"transaction_id": tid}, {"_id": 0, "receipt_number": 1, "student_id": 1})
    if not owner:
        return {"exists": False}
    st = await db.students.find_one({"student_id": owner.get("student_id")}, {"_id": 0, "first_name": 1, "last_name": 1, "admission_number": 1}) or {}
    return {"exists": True, "receipt_number": owner.get("receipt_number"),
            "student_name": f"{st.get('first_name', '')} {st.get('last_name', '')}".strip(), "admission_number": st.get("admission_number")}


def _split_parts(split) -> list:
    """[(label, amount)] for a split payment's {mode: amount} breakdown (zero amounts dropped).
    Empty for non-split payments, so callers can use it as a flag."""
    parts = []
    if isinstance(split, dict):
        for mode, amt in split.items():
            try:
                amt = round(float(amt or 0), 2)
            except (TypeError, ValueError):
                continue
            if amt > 0:
                parts.append((_payment_mode_label(mode), amt))
    return parts


def _draw_receipt_copy(c, x, y, w, h, d, copy_label):
    """Draw one receipt copy inside the box whose bottom-left corner is (x, y).

    Font sizes and vertical rhythm are taken from the school's reference
    receipt (measured off the supplied PDF), so a printed copy matches it:
    9pt payment line, 10pt school block, 7.5pt details, 6pt fee table.
    `copy_label` is "Office Copy" or "Student Copy"; the caller does every
    database lookup, so both copies always render identical content.
    """
    pad = 11
    ix = x + pad                 # inner left edge
    iw = w - 2 * pad             # inner width
    rx = x + w - pad             # inner right edge
    cx = x + w / 2               # centre line
    grey = colors.HexColor("#555555")
    line_col = colors.HexColor("#999999")

    c.setStrokeColor(colors.HexColor("#333333"))
    c.setLineWidth(0.8)
    c.rect(x, y, w, h)

    top = y + h - 12
    c.setFillColor(colors.black)

    # ── Payment id + print date (reference: 9pt, baseline at the block top) ───
    c.setFont(_PDF_FONT_REG, 9)
    c.drawString(ix, top, f"Payment ID:{d['payment_id']}")
    c.drawRightString(rx, top, f"Date: {d['print_date']}")

    # ── School identity: 10pt, name bold, then two address lines and phones ──
    c.setFont(_PDF_FONT_BOLD, 10)
    c.drawCentredString(cx, top - 21.7, _SCHOOL_NAME)
    c.setFont(_PDF_FONT_REG, 10)
    c.setFillColor(grey)
    for i, ln in enumerate(_SCHOOL_ADDR):
        c.drawCentredString(cx, top - 36.0 - i * 14.2, ln)
    c.drawCentredString(cx, top - 64.5, _SCHOOL_CALL)
    c.setFillColor(colors.black)

    # ── "Fee Receipt" / copy label band ───────────────────────────────────────
    band_y = top - 88.0
    c.setFillColor(colors.HexColor("#f1f1f1"))
    c.setStrokeColor(line_col)
    c.setLineWidth(0.5)
    c.rect(ix, band_y, iw, 14, stroke=1, fill=1)
    c.setFillColor(colors.black)
    c.setFont(_PDF_FONT_BOLD, 9)
    c.drawString(ix + 4, band_y + 4, "Fee Receipt")
    c.drawRightString(rx - 4, band_y + 4, copy_label)

    # ── Student details: label left, second field right-aligned ───────────────
    c.setFont(_PDF_FONT_REG, 7.5)
    for i, (left, right) in enumerate((
        (f"Student Name: {d['student_name']}", f"Sec: {d['section']}"),
        (f"Father Name: {d['father_name']}",   f"Session: {d['session']}"),
        (f"Class: {d['class_name']}",          f"Admission No: {d['admission_no']}"),
    )):
        ly = top - 105.0 - i * 11.0
        c.drawString(ix, ly, left)
        c.drawRightString(rx, ly, right)

    # ── Fee table: 6pt, left-aligned columns as in the reference ──────────────
    cols = [0.015, 0.30, 0.47, 0.63, 0.73, 0.865]
    xs = [ix + f * iw for f in cols]
    headers = ["Fees Type", "Fees Code", "Amount", "Fine", "Discount", "Total"]
    row_h = 13.5
    hdr_top = top - 148.0

    def _clip(text, limit):
        text = str(text)
        while text and c.stringWidth(text, _PDF_FONT_REG, 6) > limit:
            text = text[:-1]
        return text

    # header
    c.setFillColor(colors.HexColor("#f1f1f1"))
    c.rect(ix, hdr_top, iw, row_h, stroke=1, fill=1)
    c.setFillColor(colors.black)
    c.setFont(_PDF_FONT_BOLD, 6)
    for i, htxt in enumerate(headers):
        c.drawString(xs[i], hdr_top + 4.5, htxt)

    # rows — capped to what fits above the totals block
    reserved = 58 + (12 if d.get("split_parts") else 0)   # the split breakdown line needs its own space
    max_rows = max(1, int((hdr_top - (y + pad + reserved)) // row_h))
    visible = d["rows"][:max_rows]
    overflow = len(d["rows"]) - len(visible)
    if overflow > 0:
        visible = visible[:-1]
        overflow += 1

    body_top = hdr_top
    c.setFont(_PDF_FONT_REG, 6)
    for row in visible:
        body_top -= row_h
        c.setFillColor(colors.white)
        c.rect(ix, body_top, iw, row_h, stroke=1, fill=1)
        c.setFillColor(colors.black)
        cells = [row["fees_type"], row["fees_code"],
                 _money(row["amount"]), _money(row["fine"]),
                 _money(row["discount"]), _money(row["total"])]
        for i, cell in enumerate(cells):
            if i < 2:
                # Fee type / code: shrink a long name to fit its column rather than cutting characters off
                limit = (cols[i + 1] - cols[i]) * iw - 4
                fs = 6.0
                while fs > 4.0 and c.stringWidth(str(cell), _PDF_FONT_REG, fs) > limit:
                    fs -= 0.25
                c.setFont(_PDF_FONT_REG, fs)
                c.drawString(xs[i], body_top + 4.5, _clip(cell, limit) if fs <= 4.0 else str(cell))
                c.setFont(_PDF_FONT_REG, 6)
            else:
                c.drawString(xs[i], body_top + 4.5, cell)

    if overflow > 0:
        body_top -= row_h
        c.setFillColor(colors.white)
        c.rect(ix, body_top, iw, row_h, stroke=1, fill=1)
        c.setFillColor(colors.black)
        rest = d["rows"][len(visible):]
        c.drawString(xs[0], body_top + 4.5, _clip(f"+ {overflow} more fee line(s)",
                                                  (cols[2] - cols[0]) * iw - 4))
        for i, key in ((2, "amount"), (3, "fine"), (4, "discount"), (5, "total")):
            c.drawString(xs[i], body_top + 4.5,
                         _money(sum(float(r[key] or 0) for r in rest)))

    c.setStrokeColor(line_col)
    c.setLineWidth(0.5)
    for xe in xs[1:]:
        c.line(xe - 2, body_top, xe - 2, hdr_top + row_h)

    # ── Payment meta (left) and totals (right) ────────────────────────────────
    meta_top = body_top - 17
    c.setFont(_PDF_FONT_REG, 7.5)
    c.drawString(ix, meta_top, f"Payment Date: {d['payment_date']}")
    c.setFont(_PDF_FONT_BOLD, 9)
    c.drawRightString(rx, meta_top - 1.5, f"Grand Total : {_money(d['grand_total'])}")
    c.setFont(_PDF_FONT_REG, 7.5)
    c.drawString(ix, meta_top - 11.3, f"Collected By: {d['collected_by']}")
    c.setFont(_PDF_FONT_BOLD, 9)
    c.drawRightString(rx, meta_top - 14.3, f"Paid : {_money(d['paid'])}")

    # ── Words / mode / status ─────────────────────────────────────────────────
    c.setFont(_PDF_FONT_REG, 7.5)
    c.drawCentredString(cx, meta_top - 30.0, f"In Words : {d['in_words']}")
    c.drawString(ix, meta_top - 47.3, f"Payment Mode : {d['payment_mode']}")
    c.drawRightString(rx, meta_top - 47.3, f"Status: {d['status']}")
    # Split payment: show what was paid by each mode, e.g. Cash Rs.1,000.00 + Online Rs.2,000.00 = Total Rs.3,000.00
    if d.get("split_parts"):
        line = " + ".join(f"{lbl} {_money(amt)}" for lbl, amt in d["split_parts"]) + f" = Total {_money(d['paid'])}"
        size = 7.5
        while size > 5.5 and c.stringWidth(line, _PDF_FONT_BOLD, size) > iw:
            size -= 0.25
        c.setFont(_PDF_FONT_BOLD, size)
        c.drawString(ix, meta_top - 58.0, line)



# ─── Receipt PDF ──────────────────────────────────────────────────────────────

def _receipt_rows(entries, fee_code) -> list:
    """Receipt table rows for a set of ledger entries, in due-date order. A month's tuition and e-learning fee print as
    ONE line (amounts added together). Display only."""
    rows = []
    _merge_at = {}   # (month, due date) -> index of that month's tuition row, so e-learning joins it
    for e in _receipt_display_order(entries):
        row = {
            "fees_type": e.get("description", "") or "—",
            "fees_code": fee_code(e),
            "amount":    e.get("gross_amount", 0),
            "fine":      e.get("late_fee_applied", 0),
            "discount":  e.get("concession_amount", 0),
            "total":     e.get("net_amount", 0),
        }
        key = (str(e.get("month") or ""), str(e.get("due_date") or "")[:10])
        comp = e.get("fee_component")
        if comp == "tuition" and key[0]:
            _merge_at[key] = len(rows)
        elif comp == "e_learning" and key in _merge_at and key[0]:
            t = rows[_merge_at[key]]
            for f in ("amount", "fine", "discount", "total"):
                t[f] = round(float(t[f] or 0) + float(row[f] or 0), 2)
            t["fees_type"] = "Tuition + E-Learning Fee"
            continue
        rows.append(row)
    return rows


async def _collector_label(collector: str) -> str:
    """"Collected By" stores the collector's user_id / employee_id (or old free text): show a readable name."""
    label = "—"
    if collector:
        emp = await db.employees.find_one({"$or": [{"employee_id": collector}, {"user_id": collector}]},
                                          {"_id": 0, "employee_id": 1, "first_name": 1, "last_name": 1})
        if emp:
            nm = f"{emp.get('first_name', '')} {emp.get('last_name', '')}".strip()
            label = f"{nm}({emp['employee_id']})" if nm else emp["employee_id"]
        else:
            u = await db.users.find_one({"user_id": collector}, {"_id": 0, "name": 1})
            if u and u.get("name"):
                label = u["name"]
            elif not collector.startswith("user_"):
                label = collector
    return label


def _sheet_position(value) -> str:
    v = str(value or "top").strip().lower()
    if v not in ("top", "bottom", "both"):
        raise HTTPException(status_code=400, detail="position must be top, bottom or both")
    return v


def _render_receipt_pdf(receipt_data: dict, position: str = "top"):
    rows = receipt_data["rows"]
    # ── One portrait A4 sheet that can serve TWO students: each receipt is a row [Office Copy | Student Copy], printed on
    # the TOP half, the BOTTOM half, or both halves (the same receipt twice). A half-used sheet can be fed again for the
    # next student. Every copy is a ~9.7 cm wide x 12 cm tall box. The text is scaled to the box width, and shrinks (never below
    # 0.75x) only for a long fee list; a list longer than that collapses into the "+ N more fee line(s)" row.
    buffer = io.BytesIO()
    page_w, page_h = A4
    c = _pdfcanvas.Canvas(buffer, pagesize=A4)
    c.setTitle(f"Fee Receipt {receipt_data['payment_id']}")

    # Printers cannot print to the very edge of the paper (about 4-5 mm is lost), so the outer borders need a clear side
    # margin of 16 pt (5.6 mm): each copy is then ~9.7 cm wide and 13.5 cm tall.
    margin, gutter, row_gap = 16, 12, 16
    # The photo of a printed receipt showed the bottom border falling off the paper, so the copies are 12 cm tall and start
    # 5 mm from the top edge (the least most printers can reach), which keeps the whole box, bottom border included, on a
    # shorter sheet.
    box_w, box_h = (page_w - 2 * margin - gutter) / 2, 12 * 72 / 2.54
    top_margin = 14
    base_h = 252 + max(0, len(rows) - 1) * 13.5 + (12 if receipt_data["split_parts"] else 0)
    k = min(1.8, box_w / 274.5, box_h / base_h)
    if k < 0.75:
        k = 0.75                                                       # a very long list: surplus rows collapse into one line
    draw_w, draw_h = box_w / k, box_h / k

    all_tops = [page_h - top_margin, page_h - top_margin - box_h - row_gap]
    row_tops = {"top": all_tops[:1], "bottom": all_tops[1:], "both": all_tops}[position]
    for row_top in row_tops:
        for idx, label in enumerate(("Office Copy", "Student Copy")):
            c.saveState()
            c.translate(margin + idx * (box_w + gutter), row_top - box_h)
            c.scale(k, k)
            _draw_receipt_copy(c, 0, 0, draw_w, draw_h, receipt_data, label)
            c.restoreState()

    # Dashed cut lines: one vertical between the two copies, one horizontal between the two rows
    c.setStrokeColor(colors.HexColor("#999999"))
    c.setLineWidth(0.6)
    c.setDash(4, 3)
    mid_x = margin + box_w + gutter / 2
    mid_y = page_h - top_margin - box_h - row_gap / 2
    for row_top in row_tops:
        c.line(mid_x, row_top + 6, mid_x, row_top - box_h - 6)
    if position != "bottom":
        c.line(margin, mid_y, page_w - margin, mid_y)      # the line between the two students (printed once, with the top half)
    c.setDash()

    def _cut_label(x, y, rotate):
        c.saveState()
        c.translate(x, y)
        if rotate:
            c.rotate(90)
        c.setFont(_PDF_FONT_REG, 6.5)
        lw = c.stringWidth("CUT HERE", _PDF_FONT_REG, 6.5)
        c.setFillColor(colors.white)
        c.rect(-lw / 2 - 4, -3.2, lw + 8, 7.5, stroke=0, fill=1)
        c.setFillColor(colors.HexColor("#999999"))
        c.drawCentredString(0, -2, "CUT HERE")
        c.restoreState()

    for row_top in row_tops:
        _cut_label(mid_x, row_top - box_h / 2, True)
    if position != "bottom":
        _cut_label(page_w / 2, mid_y, False)
    c.showPage()
    c.save()
    buffer.seek(0)
    # FeesReceipt_StudentName.pdf — strip anything that isn't alphanumeric so the
    # name is safe in a Content-Disposition header and on every filesystem.
    _safe_name = "".join(
        ch for ch in receipt_data["student_name"].title() if ch.isalnum()
    ) or "Student"
    filename = f"FeesReceipt_{_safe_name}.pdf"
    return StreamingResponse(
        buffer, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


@router.get("/fees/receipt/combined/pdf")
async def download_combined_receipt_pdf(request: Request, student_id: str, ledger_ids: str, position: str = "top"):
    """ONE receipt for several fees that were paid separately (e.g. in different sittings): lists every selected paid fee
    and the receipts they were paid on. Only fully paid fees can be combined. Nothing is recorded or changed."""
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    ids = sorted({x.strip() for x in ledger_ids.split(",") if x.strip()})
    if not ids:
        raise HTTPException(status_code=400, detail="Select the paid fees to put on one receipt.")
    if len(ids) > 200:
        raise HTTPException(status_code=400, detail="Too many fees selected.")
    student = await db.students.find_one({"student_id": student_id}, {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    entries = await db.student_ledger.find({"ledger_id": {"$in": ids}, "student_id": student_id}, {"_id": 0}).to_list(500)
    if len(entries) != len(ids):
        raise HTTPException(status_code=404, detail="Some of the selected fees were not found for this student.")
    if any(e.get("status") != "paid" for e in entries):
        raise HTTPException(status_code=400, detail="Only fully paid fees can be put on a combined receipt.")

    pay_ids = sorted({e.get("payment_id") for e in entries if e.get("payment_id")})
    payments = await db.fee_payments.find({"payment_id": {"$in": pay_ids}, "reversed": {"$ne": True}}, {"_id": 0}).to_list(500)

    def _dmy(v):
        return _iso_to_dmy(v).replace("/", "-")

    def _fee_code(e):
        m = e.get("month")
        if m:
            try:
                return datetime.strptime(str(m)[:7], "%Y-%m").strftime("%b")
            except (ValueError, TypeError):
                pass
        return (e.get("fee_component", "") or "").replace("_", " ").title()

    rows = _receipt_rows(entries, _fee_code)
    grand_total = round(sum(float(r["total"] or 0) for r in rows), 2)
    paid = round(sum(float(e.get("amount_paid") or e.get("net_amount") or 0) for e in entries), 2)
    receipts = []
    for e in sorted(entries, key=lambda x: str(x.get("paid_date") or "")):
        rn = e.get("receipt_number")
        if rn and rn not in receipts:
            receipts.append(rn)
    ref = (receipts[0] if receipts else "Combined") + (f" +{len(receipts) - 1} more" if len(receipts) > 1 else "")
    modes = []
    for pm in payments:
        lbl = _payment_mode_label(pm.get("payment_method"))
        if lbl not in modes:
            modes.append(lbl)
    collectors = sorted({pm.get("collected_by") for pm in payments if pm.get("collected_by")})
    last_paid = max((str(e.get("paid_date") or "")[:10] for e in entries), default="")
    receipt_data = {
        "payment_id":   ref,
        "print_date":   datetime.now(timezone.utc).strftime("%d-%m-%Y"),
        "student_name": f"{student.get('first_name','')} {student.get('last_name','')}".strip() or "—",
        "father_name":  student.get("parent_name") or "—",
        "class_name":   student.get("class_name", "") or "—",
        "section":      student.get("section", "") or "—",
        "session":      student.get("academic_year") or "—",
        "admission_no": student.get("admission_number", "") or "—",
        "rows":         rows,
        "payment_date": _dmy(last_paid),
        "collected_by": (await _collector_label(collectors[0])) if len(collectors) == 1 else ("Multiple" if collectors else "—"),
        "grand_total":  grand_total,
        "paid":         paid,
        "in_words":     _amount_in_words(paid),
        "payment_mode": " + ".join(modes) or "—",
        "split_parts":  [],
        "status":       "Paid",
    }
    await create_audit_log("fee_payment", student_id, "combined_receipt",
                           {"ledger_ids": ids, "receipts": receipts, "amount": paid}, await get_current_user(request))
    return _render_receipt_pdf(receipt_data, _sheet_position(position))


@router.get("/fees/receipt/{payment_id}/pdf")
async def download_receipt_pdf(payment_id: str, request: Request, ledger_id: Optional[str] = None, position: str = "top"):
    await get_current_user(request)

    payment = await db.fee_payments.find_one({"payment_id": payment_id}, {"_id": 0})
    if not payment:
        raise HTTPException(status_code=404, detail="Payment not found")

    student = await db.students.find_one({"student_id": payment["student_id"]}, {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    # Per-fee receipt: when a specific ledger entry is requested (the receipt
    # button next to a single fee row), scope the receipt to THAT fee only —
    # showing its own stamped receipt number / paid date / amount. This avoids
    # showing unrelated fees when a payment_id link is shared or imprecise.
    scoped_entry = None        # set when the receipt is scoped to one fee
    entry_payments = []        # every payment made toward that one fee (oldest-first)
    if ledger_id:
        scoped = await db.student_ledger.find_one({"ledger_id": ledger_id}, {"_id": 0})
        if scoped:
            entries = [scoped]
            scoped_entry = scoped
            # All payments that touched this fee — so the receipt lists each
            # part-payment (e.g. Rs.500 + Rs.500) with a running total + balance.
            entry_payments = await db.fee_payments.find(
                {"student_id": payment["student_id"], "installment_ids": ledger_id,
                 "reversed": {"$ne": True}, "reversal_of": {"$exists": False}}, {"_id": 0}
            ).to_list(200)
            entry_payments.sort(key=lambda p: str(p.get("payment_date") or p.get("created_at") or ""))
            payment = {
                **payment,
                "receipt_number": scoped.get("receipt_number") or payment.get("receipt_number"),
                "payment_date": scoped.get("paid_date") or payment.get("payment_date"),
                # The amount receipted for this fee = what's been paid on it.
                "amount": round(float(scoped.get("amount_paid") or scoped.get("net_amount", 0)), 2),
            }
        else:
            ledger_ids = payment.get("installment_ids", [])
            entries = await db.student_ledger.find(
                {"ledger_id": {"$in": ledger_ids}}, {"_id": 0}
            ).to_list(100)
    else:
        # Fetch ledger entries paid in this payment
        ledger_ids = payment.get("installment_ids", [])
        entries = await db.student_ledger.find(
            {"ledger_id": {"$in": ledger_ids}}, {"_id": 0}
        ).to_list(100)

    # ── Build the data both copies share ──────────────────────────────────────
    # Nothing below changes what was paid or recorded — it only shapes the
    # existing payment/ledger data into the reference receipt's field order.
    def _dmy(s):
        return _iso_to_dmy(s).replace("/", "-")

    def _fee_code(e):
        m = e.get("month")
        if m:
            try:
                return datetime.strptime(str(m)[:7], "%Y-%m").strftime("%b")
            except (ValueError, TypeError):
                pass
        return (e.get("fee_component", "") or "").replace("_", " ").title()

    rows = _receipt_rows(entries, _fee_code)
    if not rows:   # defensive: never print an empty table
        rows = [{"fees_type": "Fee Payment", "fees_code": "—",
                 "amount": payment.get("amount", 0), "fine": 0,
                 "discount": 0, "total": payment.get("amount", 0)}]

    grand_total = round(sum(float(r["total"] or 0) for r in rows), 2)
    paid = round(float(payment.get("amount", 0) or 0), 2)

    # "Collected By" stores the collector's user_id — resolve it to a readable
    # name plus employee code ("Raju Ghosh(SFE003)"), as the reference prints it.
    # An id we can't resolve (deleted user) is shown as an em dash rather than
    # leaking an internal identifier onto a receipt the parent keeps.
    _collector = payment.get("collected_by") or ""
    collected_label = "—"
    if _collector:
        # The field is not one kind of id: staff-collected payments store an
        # employee_id, a few admin-collected ones store a user_id, and old seed
        # rows store free text. Try employee first — it carries the code the
        # reference receipt prints — then fall back to the user record.
        _emp = await db.employees.find_one(
            {"$or": [{"employee_id": _collector}, {"user_id": _collector}]},
            {"_id": 0, "employee_id": 1, "first_name": 1, "last_name": 1},
        )
        if _emp:
            _nm = f"{_emp.get('first_name', '')} {_emp.get('last_name', '')}".strip()
            collected_label = f"{_nm}({_emp['employee_id']})" if _nm else _emp["employee_id"]
        else:
            _u = await db.users.find_one({"user_id": _collector}, {"_id": 0, "name": 1})
            if _u and _u.get("name"):
                collected_label = _u["name"]
            elif not _collector.startswith("user_"):
                collected_label = _collector   # legacy free text, e.g. "seed_script"

    receipt_data = {
        "payment_id":   payment.get("receipt_number", "") or payment_id,
        "print_date":   datetime.now(timezone.utc).strftime("%d-%m-%Y"),
        "student_name": f"{student.get('first_name','')} {student.get('last_name','')}".strip() or "—",
        "father_name":  student.get("parent_name") or "—",
        "class_name":   student.get("class_name", "") or "—",
        "section":      student.get("section", "") or "—",
        "session":      student.get("academic_year") or payment.get("academic_year") or "—",
        "admission_no": student.get("admission_number", "") or "—",
        "rows":         rows,
        "payment_date": _dmy(payment.get("payment_date", "")),
        "collected_by": collected_label,
        "grand_total":  grand_total,
        "paid":         paid,
        "in_words":     _amount_in_words(paid),
        "payment_mode": _payment_mode_label(payment.get("payment_method")),
        "split_parts":  _split_parts(payment.get("split_payments")),
        "status":       "REVERSED" if payment.get("reversed") else ("PART-REVERSED" if payment.get("reversed_ledger_ids") else ("Paid" if paid >= grand_total - 0.01 else "Partial")),
    }

    return _render_receipt_pdf(receipt_data, _sheet_position(position))


# ─── Receipt (in-app view) ─────────────────────────────────────────────────────

# Amount-in-words lives with the receipt layout above (_amount_in_words):
# the in-app details endpoint and the PDF must read the same wording, and
# that implementation also spells out paise.

def _month_code(month_str, fee_component: str) -> str:
    """'2025-09' -> 'Sep'; falls back to the fee component name."""
    if month_str and isinstance(month_str, str) and re.match(r"^\d{4}-\d{2}$", month_str):
        try:
            return datetime.strptime(month_str, "%Y-%m").strftime("%b")
        except Exception:
            pass
    return (fee_component or "").replace("_", " ").title()


@router.get("/fees/receipt/{payment_id}/details")
async def get_receipt_details(payment_id: str, request: Request):
    """Structured data for the in-app fee receipt screen — same underlying
    payment/ledger data as the printable PDF (download_receipt_pdf above),
    shaped as JSON instead of rendered into a document."""
    await get_current_user(request)

    payment = await db.fee_payments.find_one({"payment_id": payment_id}, {"_id": 0})
    if not payment:
        raise HTTPException(status_code=404, detail="Payment not found")

    student = await db.students.find_one({"student_id": payment["student_id"]}, {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    ledger_ids = payment.get("installment_ids", [])
    entries = await db.student_ledger.find(
        {"ledger_id": {"$in": ledger_ids}}, {"_id": 0}
    ).to_list(100)

    school = await db.school_settings.find_one({"_id": "profile"}, {"_id": 0}) or {}
    school_name = school.get("school_name") or "Shemford Futuristic School"
    address_line = ", ".join(
        b for b in [school.get("address"), school.get("city"), school.get("state"), school.get("pincode")] if b
    ) or "Tikarkhanji, Sudpur, Katwa, Purba Bardhaman, West Bengal, India, 713150"
    school_phone = school.get("phone") or "+91 8649844075 / +91 8649818465"

    # Same resolution as the PDF receipt: `collected_by` is not one kind of id —
    # staff-collected payments store an employee_id, some admin-collected ones
    # store a user_id, and old seed rows store free text. Try employee first
    # (it carries the printable code), then the user record, then legacy text.
    collected_by_name = ""
    collected_by_code = ""
    cb_id = payment.get("collected_by") or ""
    if cb_id:
        cb_employee = await db.employees.find_one(
            {"$or": [{"employee_id": cb_id}, {"user_id": cb_id}]},
            {"_id": 0, "employee_id": 1, "first_name": 1, "last_name": 1},
        )
        if cb_employee:
            collected_by_name = f"{cb_employee.get('first_name','')} {cb_employee.get('last_name','')}".strip()
            collected_by_code = cb_employee.get("employee_id", "")
        else:
            cb_user = await db.users.find_one({"user_id": cb_id}, {"_id": 0, "name": 1})
            if cb_user and cb_user.get("name"):
                collected_by_name = cb_user["name"]
            elif not cb_id.startswith("user_"):
                collected_by_name = cb_id  # legacy free text, e.g. "seed_script"

    total_paid = round(float(payment.get("amount", 0)), 2)
    n_entries = len(entries)
    items = []
    for e in _receipt_display_order(entries):
        net = float(e.get("net_amount", 0))
        bal = 0.0 if e.get("status") == "paid" else float(e.get("remaining_balance", 0) or 0)
        paid_here = total_paid if n_entries == 1 else (round(net - bal, 2) if bal > 0 else net)
        items.append({
            "fees_type": e.get("description", ""),
            "fees_code": _month_code(e.get("month"), e.get("fee_component", "")),
            "amount": paid_here,
            "fine": round(float(e.get("late_fee_applied", 0) or 0), 2),
            "discount": round(float(e.get("concession_amount", 0) or 0), 2),
            "total": paid_here,
        })
    if not items:
        items.append({
            "fees_type": "Fee Payment", "fees_code": "", "amount": total_paid,
            "fine": 0.0, "discount": 0.0, "total": total_paid,
        })

    return {
        "payment_id": payment.get("payment_id"),
        "receipt_number": payment.get("receipt_number", ""),
        "generated_date": date.today().isoformat(),
        "school_name": school_name,
        "school_address": address_line,
        "school_phone": school_phone,
        "student_name": f"{student.get('first_name','')} {student.get('last_name','')}".strip(),
        "father_name": student.get("parent_name") or "",
        "class_name": student.get("class_name", ""),
        "section": student.get("section", ""),
        "session": student.get("academic_year", ""),
        "admission_number": student.get("admission_number", ""),
        "items": items,
        "payment_date": payment.get("payment_date", ""),
        "collected_by": collected_by_name,
        "collected_by_code": collected_by_code,
        "grand_total": total_paid,
        "paid": total_paid,
        "in_words": _amount_in_words(total_paid),
        "payment_mode": _payment_mode_label(payment.get("payment_method")),
        # Per-mode amounts for a split payment (empty list otherwise); they add up to `paid`.
        "split_breakdown": [{"mode": lbl, "amount": amt} for lbl, amt in _split_parts(payment.get("split_payments"))],
        "status": "Paid",
        "remarks": payment.get("remarks") or "",
    }


# ─── Payment history ──────────────────────────────────────────────────────────

@router.get("/fees/payments")
async def get_fee_payments(request: Request, student_id: Optional[str] = None):
    user = await get_current_user(request)
    query = {}

    if user["role"] == UserRole.PARENT:
        children = await db.students.find(
            {"$or": [{"parent_email": user.get("email", "")}, {"parent_id": user["user_id"]}], "is_active": True},
            {"_id": 0, "student_id": 1}
        ).to_list(20)
        child_ids = [c["student_id"] for c in children]
        if not child_ids:
            return []
        query["student_id"] = student_id if student_id and student_id in child_ids else {"$in": child_ids}
    elif user["role"] == UserRole.STUDENT:
        stu = await db.students.find_one({"user_id": user["user_id"]}, {"_id": 0, "student_id": 1})
        if not stu:
            return []
        query["student_id"] = stu["student_id"]
    elif user["role"] in [UserRole.ADMIN, UserRole.ACCOUNTANT]:
        if student_id:
            query["student_id"] = student_id
        # No student_id = admin sees all payments (no filter)
    elif user["role"] == UserRole.TEACHER:
        raise HTTPException(status_code=403, detail="Teachers cannot access fee data")

    return await db.fee_payments.find(query, {"_id": 0}).sort("payment_date", -1).to_list(1000)


# ─── Legacy compatibility endpoints ───────────────────────────────────────────

@router.get("/fees/class-config")
async def get_class_fee_config_legacy(request: Request):
    """Legacy endpoint — returns component configs in the old class-config format."""
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    academic_year = current_academic_year()
    configs = await db.fee_component_configs.find(
        {"academic_year": academic_year, "is_active": True}, {"_id": 0}
    ).sort("class_name", 1).to_list(500)
    return configs


@router.get("/fees/student/{student_id}")
async def get_student_fees_legacy(student_id: str, request: Request):
    """Legacy compatibility — delegates to /fees/ledger/{student_id}."""
    return await get_student_ledger(student_id, request)


@router.get("/fees/structure")
async def get_fee_structures(request: Request, class_name: Optional[str] = None):
    await get_current_user(request)
    academic_year = current_academic_year()
    q = {"academic_year": academic_year, "is_active": True}
    if class_name:
        q["class_name"] = class_name
    return await db.fee_component_configs.find(q, {"_id": 0}).sort("class_name", 1).to_list(500)


# ─── Student Search (for Collect Fees tab search bar) ─────────────────────────

@router.get("/fees/search-students")
async def search_students_for_fees(
    request: Request,
    q: str = "",
    academic_year: Optional[str] = None,
):
    """
    Search students by name, roll number, or admission number.
    Used by the fee collection search bar. Returns up to 10 results.
    Roles: admin, accountant, teacher.
    """
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT, UserRole.TEACHER)(request)

    if not q or len(q.strip()) < 1:
        return []

    escaped = re.escape(q.strip())

    query: dict = {
        "is_active": True,
        "$or": [
            {"first_name": {"$regex": escaped, "$options": "i"}},
            {"last_name": {"$regex": escaped, "$options": "i"}},
            {"roll_number": {"$regex": escaped, "$options": "i"}},
            {"admission_number": {"$regex": escaped, "$options": "i"}},
        ],
    }
    if academic_year:
        query["academic_year"] = academic_year

    students = await db.students.find(
        query,
        {
            "_id": 0,
            "student_id": 1,
            "first_name": 1,
            "last_name": 1,
            "admission_number": 1,
            "roll_number": 1,
            "class_name": 1,
            "section": 1,
            "stream": 1,
            "fee_status": 1,
        },
    ).limit(10).to_list(10)

    return [
        {
            "student_id": s["student_id"],
            "name": f"{s['first_name']} {s['last_name']}",
            "admission_number": s.get("admission_number", ""),
            "roll_number": s.get("roll_number", ""),
            "class_name": s.get("class_name", ""),
            "section": s.get("section", ""),
            "stream": s.get("stream"),
            "fee_status": s.get("fee_status", "pending"),
        }
        for s in students
    ]


# ─────────────────────────────────────────────────────────────────────────────
# Reports: Fees Collection & Due Fees (admin / accountant)
# ─────────────────────────────────────────────────────────────────────────────

def _duration_range(duration: Optional[str], start_date: Optional[str], end_date: Optional[str]):
    """Resolve a (start, end) YYYY-MM-DD inclusive range from a duration keyword."""
    today = datetime.now().date()
    if duration == "custom":
        return (start_date or today.isoformat(), end_date or today.isoformat())
    if duration == "yesterday":
        d = today.replace(day=today.day) if today.day > 1 else today
        from datetime import timedelta
        y = today - timedelta(days=1)
        return (y.isoformat(), y.isoformat())
    from datetime import timedelta
    if duration == "this_week":
        start = today - timedelta(days=today.weekday())
        return (start.isoformat(), today.isoformat())
    if duration == "last_week":
        end = today - timedelta(days=today.weekday() + 1)
        start = end - timedelta(days=6)
        return (start.isoformat(), end.isoformat())
    if duration == "this_month":
        start = today.replace(day=1)
        return (start.isoformat(), today.isoformat())
    if duration == "last_month":
        first_of_this = today.replace(day=1)
        last_of_prev = first_of_this - timedelta(days=1)
        first_of_prev = last_of_prev.replace(day=1)
        return (first_of_prev.isoformat(), last_of_prev.isoformat())
    if duration == "this_year":
        # Academic year: April 1 → March 31
        if today.month >= 4:
            start = today.replace(month=4, day=1)
        else:
            start = today.replace(year=today.year - 1, month=4, day=1)
        return (start.isoformat(), today.isoformat())
    # default: today
    return (today.isoformat(), today.isoformat())


@router.get("/fees/reports/collection")
async def report_fees_collection(
    request: Request,
    duration: str = "today",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    class_name: Optional[str] = None,
    section: Optional[str] = None,
    fee_type: Optional[str] = None,
    fee_component: Optional[str] = None,
    fee_month: Optional[str] = None,  # MM — matches due_date month, any year
    payment_method: Optional[str] = None,
    student_id: Optional[str] = None,
    academic_year: Optional[str] = None,
    rollup: str = "monthly",
):
    """Fees Collection Report — JSON for the dashboard."""
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    academic_year = await enforce_session_scope(user, request, academic_year, admin_all_sessions=True)
    return await _collect_report_rows(
        collected_by=request.query_params.get("collected_by") or None,
        duration=duration, start_date=start_date, end_date=end_date,
        class_name=class_name, section=section, fee_type=fee_type,
        fee_component=fee_component, fee_month=fee_month,
        payment_method=payment_method, student_id=student_id,
        academic_year=academic_year,
    )


def _collected_by_payment(entry: dict, payment_id) -> float:
    """What this one payment actually put towards this fee.

    A fee paid in instalments is linked to several payments, so adding its full net amount for each of them
    double-counts. Each payment's share is recorded in the entry's `payment_allocations`; fees written before
    allocations existed have none, and fall back to the full net amount.
    """
    allocations = entry.get("payment_allocations") or []
    if not allocations:
        return float(entry.get("net_amount", 0))
    return round(sum(float(a.get("amount", 0)) for a in allocations if a.get("payment_id") == payment_id), 2)


async def _collect_report_rows(
    duration: str = "today",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    class_name: Optional[str] = None,
    section: Optional[str] = None,
    fee_type: Optional[str] = None,
    fee_component: Optional[str] = None,
    fee_month: Optional[str] = None,
    payment_method: Optional[str] = None,
    student_id: Optional[str] = None,
    academic_year: Optional[str] = None,
    collected_by: Optional[str] = None,
) -> list:
    """Internal: shared query body used by JSON, PDF, and Excel report endpoints."""
    pay_query: dict = {}
    if _collector_filter(collected_by) is not None:      # only the payments this person (or this role) collected
        pay_query["collected_by"] = _collector_filter(collected_by)
    if academic_year:
        pay_query["academic_year"] = academic_year
    if duration != "all_time":
        range_start, range_end = _duration_range(duration, start_date, end_date)
        try:
            from datetime import timedelta as _td
            end_excl = (datetime.strptime(range_end, "%Y-%m-%d").date() + _td(days=1)).isoformat()
        except Exception:
            end_excl = range_end + "T99"
        pay_query["payment_date"] = {"$gte": range_start, "$lt": end_excl}
    if payment_method:
        pay_query["payment_method"] = _payment_method_filter(payment_method)
    if student_id:
        pay_query["student_id"] = student_id
    payments = await db.fee_payments.find(pay_query, {"_id": 0}).sort("payment_date", -1).to_list(20000)
    if not payments:
        return []

    if not payments:
        return []

    installment_ids: list = []
    for p in payments:
        installment_ids.extend(p.get("installment_ids", []))
    installment_ids = list({i for i in installment_ids if i})

    entries = (
        await db.student_ledger.find({"ledger_id": {"$in": installment_ids}}, {"_id": 0}).to_list(50000)
        if installment_ids else []
    )
    ledger_by_id = {e["ledger_id"]: e for e in entries}

    student_ids = list({p["student_id"] for p in payments})
    students = await db.students.find(
        {"student_id": {"$in": student_ids}},
        {"_id": 0, "student_id": 1, "first_name": 1, "last_name": 1, "class_name": 1,
         "section": 1, "admission_number": 1, "phone": 1, "parent_name": 1, "parent_phone": 1}
    ).to_list(20000)
    student_map = {s["student_id"]: s for s in students}

    def norm(v: Optional[str]) -> str:
        if not v: return ""
        s = str(v).strip().lower()
        return s[6:].strip() if s.startswith("class ") else s

    class_filter   = norm(class_name)
    section_filter = norm(section)
    fee_filter     = norm(fee_type)

    # Component → display label (tuition collapsed to a single "Tuition Fee").
    def _category(e: dict) -> str:
        comp = e.get("fee_component")
        if comp and comp in _COMPONENT_LABELS:
            return _COMPONENT_LABELS[comp]
        if comp:
            return comp.replace("_", " ").title()
        return (e.get("fee_type") or "Other").replace("_", " ").title()

    # One row per (student, fee category) so each fee type shows separately
    # with its own collected amount.
    per_row: dict = {}
    for p in payments:
        s = student_map.get(p["student_id"]) or {}
        if class_filter and norm(s.get("class_name")) != class_filter:
            continue
        if section_filter and norm(s.get("section")) != section_filter:
            continue

        entry_ids = p.get("installment_ids", []) or []
        linked = [ledger_by_id[i] for i in entry_ids if i in ledger_by_id]
        if fee_component:
            linked = [e for e in linked if e.get("fee_component") == fee_component]
        if fee_month:
            linked = [e for e in linked if (e.get("due_date") or "")[5:7] == fee_month]
        if (fee_component or fee_month or fee_filter) and not linked:
            continue
        if fee_filter and not (fee_component or fee_month):
            linked = [e for e in linked if norm(e.get("fee_type")) == fee_filter]
            if not linked:
                continue

        pd = str(p.get("payment_date", ""))[:10]

        def _ensure(cat):
            key = (p["student_id"], cat)
            return per_row.setdefault(key, {
                "admission_number": s.get("admission_number", ""),
                "student_name":     f"{s.get('first_name','')} {s.get('last_name','')}".strip(),
                "mobile":           s.get("parent_phone") or s.get("phone") or "",
                "guardian":         s.get("parent_name", "") or "",
                "class_section":    f"{s.get('class_name','')}{(' (' + s.get('section') + ')') if s.get('section') else ''}",
                "fee_types":        cat,
                "payments_count":   0,
                "collected_by_ids": set(),
                "receipts": set(), "modes": set(), "txns": set(),      # what the payments behind this line were paid with
                "total_collected":  0.0,
                "last_payment_date": None,
                "due_date":         None,
            })

        def _note(row):
            row["collected_by_ids"].add(p.get("collected_by"))
            if p.get("receipt_number"):
                row["receipts"].add(p["receipt_number"])
            if p.get("payment_method"):
                row["modes"].add(_payment_mode_label(p.get("payment_method")))
            if p.get("transaction_id"):
                row["txns"].add(str(p["transaction_id"]))

        if linked:
            for e in linked:
                cat = _category(e)
                row = _ensure(cat)
                _note(row)
                row["total_collected"] += _collected_by_payment(e, p.get("payment_id"))
                row["payments_count"] += 1
                d = e.get("due_date")
                if d and (row["due_date"] is None or d > row["due_date"]):
                    row["due_date"] = d
                if pd and (row["last_payment_date"] is None or pd > row["last_payment_date"]):
                    row["last_payment_date"] = pd
        else:
            # Payment with no linked ledger entries — bucket under "Fees".
            row = _ensure("Fees")
            _note(row)
            row["total_collected"] += float(p.get("amount", 0))
            row["payments_count"] += 1
            if pd and (row["last_payment_date"] is None or pd > row["last_payment_date"]):
                row["last_payment_date"] = pd

    rows = []
    who = await _collector_display_names({i for r in per_row.values() for i in r["collected_by_ids"]})
    for row in per_row.values():
        row["total_collected"] = round(row["total_collected"], 2)
        row["collected_by"] = ", ".join(sorted({who.get(i, i or "") for i in row.pop("collected_by_ids") if i}))
        row["receipt_numbers"] = ", ".join(sorted(row.pop("receipts")))
        row["payment_modes"] = ", ".join(sorted(row.pop("modes")))
        row["transaction_ids"] = ", ".join(sorted(row.pop("txns")))
        rows.append(row)
    rows.sort(key=lambda r: (r["student_name"], r["fee_types"]))
    return rows


@router.get("/fees/reports/due")
async def report_fees_due(
    request: Request,
    class_name: Optional[str] = None,
    section: Optional[str] = None,
    fee_type: Optional[str] = None,
    fee_component: Optional[str] = None,
    fee_month: Optional[str] = None,  # MM — matches due_date month, any year
    as_of_date: Optional[str] = None,
    duration: Optional[str] = None,   # keyword range (today/this_month/...) on due_date
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    student_id: Optional[str] = None,
    academic_year: Optional[str] = None,
    student_status: str = "active",   # active | inactive | all
):
    """Due Fees Report — JSON for the dashboard."""
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    academic_year = await enforce_session_scope(user, request, academic_year, admin_all_sessions=True)
    return await _due_report_rows(
        class_name=class_name, section=section, fee_type=fee_type,
        fee_component=fee_component, fee_month=fee_month,
        as_of_date=as_of_date, duration=duration,
        start_date=start_date, end_date=end_date,
        student_id=student_id, academic_year=academic_year, student_status=student_status,
    )


async def _due_report_rows(
    class_name: Optional[str] = None,
    section: Optional[str] = None,
    fee_type: Optional[str] = None,
    fee_component: Optional[str] = None,
    fee_month: Optional[str] = None,
    as_of_date: Optional[str] = None,
    duration: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    student_id: Optional[str] = None,
    academic_year: Optional[str] = None,
    student_status: str = "active",
) -> list:
    """Internal: shared query body for JSON, PDF, and Excel due-report endpoints.

    `student_status` picks whose dues are listed: active (default, as before), inactive, or all. Only the student
    selection changes; the fee entries and balances themselves are read exactly as before."""
    ledger_query: dict = {"status": {"$in": ["pending", "overdue", "partially_paid"]}}
    if academic_year:
        ledger_query["academic_year"] = academic_year
    # Duration narrows the report to fees whose due_date falls in the selected
    # period (mirrors the Collection report's Search Duration). `as_of_date`
    # tightens the upper bound when both are supplied.
    due_filter: dict = {}
    if duration and duration != "all_time":
        rs, re_ = _duration_range(duration, start_date, end_date)
        due_filter["$gte"] = rs
        due_filter["$lte"] = re_
    if as_of_date:
        cur = due_filter.get("$lte")
        due_filter["$lte"] = min(cur, as_of_date) if cur else as_of_date
    if due_filter:
        ledger_query["due_date"] = due_filter
    if student_id:
        ledger_query["student_id"] = student_id
    # Class / fee_type filters are applied in Python with normalized matching below
    entries = await db.student_ledger.find(ledger_query, {"_id": 0}).sort("due_date", 1).to_list(10000)
    if not entries:
        return []

    student_ids = list({e["student_id"] for e in entries})
    status = (student_status or "active").strip().lower()
    if status not in ("active", "inactive", "all"):
        raise HTTPException(status_code=400, detail="student_status must be active, inactive or all")
    student_q: dict = {"student_id": {"$in": student_ids}}
    if status == "active":
        student_q["is_active"] = True
    elif status == "inactive":
        student_q["is_active"] = False
    students = await db.students.find(
        student_q,
        {"_id": 0, "student_id": 1, "first_name": 1, "last_name": 1, "class_name": 1, "is_active": 1,
         "section": 1, "admission_number": 1, "phone": 1, "parent_name": 1, "parent_phone": 1}
    ).to_list(50000)
    student_map = {s["student_id"]: s for s in students}

    def norm(v: Optional[str]) -> str:
        if not v:
            return ""
        s = str(v).strip().lower()
        return s[6:].strip() if s.startswith("class ") else s

    class_filter   = norm(class_name)
    section_filter = norm(section)
    fee_filter     = norm(fee_type)

    # One row per (student, fee category) so each fee type shows separately with
    # its own outstanding amount — mirrors the Collection report. `paid`/`balance`
    # are the entry-level amounts for that category (paid is non-zero only for
    # partially-paid fees; a fully-pending fee shows paid 0, balance = full).
    per_row: dict = {}
    for e in entries:
        s = student_map.get(e["student_id"])
        if not s:
            continue
        if class_filter and norm(s.get("class_name")) != class_filter:
            continue
        if section_filter and norm(s.get("section")) != section_filter:
            continue
        # Specific fee-category filters take precedence over the legacy bucket.
        if fee_component or fee_month:
            if fee_component and e.get("fee_component") != fee_component:
                continue
            if fee_month and (e.get("due_date") or "")[5:7] != fee_month:
                continue
        elif fee_filter and norm(e.get("fee_type")) != fee_filter:
            continue
        net = float(e.get("net_amount", 0))
        paid = float(e.get("amount_paid", 0))
        remaining = float(e.get("remaining_balance", net - paid))

        cat = _report_category(e)
        key = (e["student_id"], cat)
        agg = per_row.setdefault(key, {
            "admission_number": s.get("admission_number", ""),
            "student_name":     f"{s.get('first_name','')} {s.get('last_name','')}".strip(),
            "mobile":           s.get("parent_phone") or s.get("phone") or "",
            "guardian":         s.get("parent_name", "") or "",
            "class_section":    f"{s.get('class_name','')}{(' (' + s.get('section') + ')') if s.get('section') else ''}",
            "fee_types":        cat,
            "student_status":   "Active" if s.get("is_active") else "Inactive",
            "amount":           0.0,
            "paid":             0.0,
            "balance":          0.0,
            "entries_pending":  0,
            "oldest_due":       None,
        })
        agg["amount"]  += net
        agg["paid"]    += paid
        agg["balance"] += remaining
        agg["entries_pending"] += 1
        d = e.get("due_date") or ""
        if d and (agg["oldest_due"] is None or d < agg["oldest_due"]):
            agg["oldest_due"] = d

    rows = []
    for agg in per_row.values():
        agg["amount"]  = round(agg["amount"], 2)
        agg["paid"]    = round(agg["paid"], 2)
        agg["balance"] = round(agg["balance"], 2)
        rows.append(agg)

    rows.sort(key=lambda r: (r["student_name"], r["fee_types"]))
    return rows


# ── Report exports: PDF + Excel ──────────────────────────────────────────────

_FEE_TYPE_LABELS = {"one_time": "One Time", "monthly": "Monthly", "yearly": "Yearly"}


def _fmt_fee_types(v) -> str:
    if not v:
        return "—"
    parts = [p.strip() for p in str(v).split(",") if p.strip()]
    return ", ".join(_FEE_TYPE_LABELS.get(p, p) for p in parts) if parts else "—"


def _fmt_inr(v) -> str:
    try:
        return f"Rs.{float(v):,.2f}"
    except Exception:
        return str(v) if v not in (None, "") else "—"


def _fmt_str(v) -> str:
    return str(v) if v not in (None, "") else "—"


def _fmt_date(v) -> str:
    """Convert backend's YYYY-MM-DD into DD-MM-YYYY for display."""
    if not v:
        return "—"
    s = str(v)
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return f"{s[8:10]}/{s[5:7]}/{s[0:4]}"
    return s


# Columns used in PDF + Excel exports. Each: (header, row-key, formatter, align)
# align: 'L' = left (default), 'R' = right (numbers/amounts), 'C' = center.
COLLECTION_EXPORT_COLUMNS = [
    ("Admission No",     "admission_number",  _fmt_str,        "L"),
    ("Student Name",     "student_name",      _fmt_str,        "L"),
    ("Mobile",           "mobile",            _fmt_str,        "L"),
    ("Class (Section)",  "class_section",     _fmt_str,        "L"),
    ("Fees Type",        "fee_types",         _fmt_fee_types,  "L"),
    ("Due Date",         "due_date",          _fmt_date,       "C"),
    ("Last Payment",     "last_payment_date", _fmt_date,       "C"),
    ("Collected By",     "collected_by",      _fmt_str,        "L"),
    ("Receipt No",       "receipt_numbers",   _fmt_str,        "L"),
    ("Mode",             "payment_modes",     _fmt_str,        "L"),
    ("Transaction ID",   "transaction_ids",   _fmt_str,        "L"),
    ("Total Paid (Rs.)", "total_collected",   _fmt_inr,        "R"),
]

DUE_EXPORT_COLUMNS = [
    ("Admission No",     "admission_number",  _fmt_str,        "L"),
    ("Student Name",     "student_name",      _fmt_str,        "L"),
    ("Mobile",           "mobile",            _fmt_str,        "L"),
    ("Class (Section)",  "class_section",     _fmt_str,        "L"),
    ("Fees Type",        "fee_types",         _fmt_fee_types,  "L"),
    ("Oldest Due",       "oldest_due",        _fmt_date,       "C"),
    ("Student Status",   "student_status",    _fmt_str,        "C"),
    ("Amount (Rs.)",   "amount",            _fmt_inr,        "R"),
    ("Paid (Rs.)",     "paid",              _fmt_inr,        "R"),
    ("Balance (Rs.)",  "balance",           _fmt_inr,        "R"),
]


# Theme — matches the orange accent used elsewhere in the UI
SCHOOL_NAME = "Shemford Futuristic School"
ACCENT_HEX  = "#E88A1A"
HEADER_BG   = "#0F172A"  # dark slate to mirror the sidebar header
HEADER_FG   = "#FFFFFF"
ZEBRA_HEX   = "#F8FAFC"


def _build_excel(title: str, columns: list, rows: list) -> io.BytesIO:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

    wb = Workbook()
    ws = wb.active
    ws.title = title[:31] or "Report"

    headers = [c[0] for c in columns]
    aligns  = [c[3] if len(c) > 3 else "L" for c in columns]
    ncols   = len(columns)

    # Row 1: School name banner
    ws.cell(row=1, column=1, value=SCHOOL_NAME)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
    ws["A1"].font      = Font(bold=True, color="FFFFFF", size=14)
    ws["A1"].fill      = PatternFill("solid", fgColor=HEADER_BG.lstrip("#"))
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26

    # Row 2: Report title
    ws.cell(row=2, column=1, value=title)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=ncols)
    ws["A2"].font      = Font(bold=True, color="FFFFFF", size=11)
    ws["A2"].fill      = PatternFill("solid", fgColor=ACCENT_HEX.lstrip("#"))
    ws["A2"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 20

    # Row 3: Column headers
    head_fill = PatternFill("solid", fgColor="E2E8F0")
    head_font = Font(bold=True, color="0F172A", size=10)
    thin = Side(border_style="thin", color="CBD5E1")
    header_row_idx = 3
    for i, h in enumerate(headers, start=1):
        cell = ws.cell(row=header_row_idx, column=i, value=h)
        cell.font = head_font
        cell.fill = head_fill
        cell.alignment = Alignment(horizontal={"L": "left", "R": "right", "C": "center"}[aligns[i - 1]], vertical="center")
        cell.border = Border(top=thin, bottom=thin, left=thin, right=thin)
    ws.row_dimensions[header_row_idx].height = 22

    # Data rows
    body_font = Font(size=10, color="0F172A")
    zebra_fill = PatternFill("solid", fgColor=ZEBRA_HEX.lstrip("#"))
    for ridx, r in enumerate(rows, start=header_row_idx + 1):
        for i, (_, key, fmt, *_rest) in enumerate(columns, start=1):
            if fmt is _fmt_inr:
                # Amounts go in as numbers (so the sheet can be summed/filtered), shown to 2 decimals.
                cell = ws.cell(row=ridx, column=i, value=round(float(r.get(key) or 0), 2))
                cell.number_format = '#,##0.00'
            else:
                cell = ws.cell(row=ridx, column=i, value=fmt(r.get(key)))
            cell.font = body_font
            cell.alignment = Alignment(horizontal={"L": "left", "R": "right", "C": "center"}[aligns[i - 1]], vertical="center")
            cell.border = Border(top=thin, bottom=thin, left=thin, right=thin)
            if ridx % 2 == 0:
                cell.fill = zebra_fill

    # Totals row under the data, one sum per amount column.
    total_row = header_row_idx + 1 + len(rows)
    for i, (_, key, fmt, *_rest) in enumerate(columns, start=1):
        cell = ws.cell(row=total_row, column=i)
        if i == 1:
            cell.value = "TOTAL"
        elif fmt is _fmt_inr:
            cell.value = round(sum(float(r.get(key) or 0) for r in rows), 2)
            cell.number_format = '#,##0.00'
        cell.font = Font(bold=True, size=10, color="0F172A")
        cell.fill = PatternFill("solid", fgColor="E2E8F0")
        cell.border = Border(top=thin, bottom=thin, left=thin, right=thin)
        cell.alignment = Alignment(horizontal={"L": "left", "R": "right", "C": "center"}[aligns[i - 1]], vertical="center")

    # Column widths — measured from data, capped
    for i in range(1, ncols + 1):
        col_letter = ws.cell(row=header_row_idx, column=i).column_letter
        max_len = len(str(headers[i - 1]))
        for ridx in range(header_row_idx + 1, header_row_idx + 2 + len(rows)):
            v = ws.cell(row=ridx, column=i).value
            if v is not None:
                max_len = max(max_len, len(str(v)))
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 38)

    # Freeze the header so column titles stay visible while scrolling
    ws.freeze_panes = ws.cell(row=header_row_idx + 1, column=1)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


PDF_ROW_CAP = 500


def _build_pdf(title: str, columns: list, rows: list) -> io.BytesIO:
    from reportlab.lib.pagesizes import landscape

    total_rows = len(rows)
    truncated = total_rows > PDF_ROW_CAP
    all_rows = rows
    rows = rows[:PDF_ROW_CAP] if truncated else rows

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=landscape(A4),
        leftMargin=0.35 * inch, rightMargin=0.35 * inch,
        topMargin=0.4 * inch, bottomMargin=0.4 * inch,
        title=title,
    )
    styles = getSampleStyleSheet()

    school_style = ParagraphStyle(
        "School", parent=styles["Heading1"],
        alignment=TA_CENTER, fontSize=18, textColor=colors.HexColor(HEADER_BG),
        spaceAfter=2, leading=20,
    )
    title_style = ParagraphStyle(
        "Title", parent=styles["Heading2"],
        alignment=TA_CENTER, fontSize=12, textColor=colors.HexColor(ACCENT_HEX),
        spaceAfter=4, leading=14,
    )
    meta_style = ParagraphStyle(
        "Meta", parent=styles["Normal"],
        alignment=TA_LEFT, fontSize=8, textColor=colors.HexColor("#64748b"),
        spaceAfter=8,
    )
    foot_style = ParagraphStyle(
        "Foot", parent=styles["Normal"],
        alignment=TA_CENTER, fontSize=7, textColor=colors.HexColor("#94a3b8"),
    )

    elements = [
        Paragraph(SCHOOL_NAME, school_style),
        Paragraph(title, title_style),
    ]
    if truncated:
        elements.append(Paragraph(f"Showing {len(rows)} of {total_rows} rows; the TOTAL row covers all {total_rows}.", meta_style))

    # Build the data grid
    data = [[c[0] for c in columns]]
    for r in rows:
        data.append([fmt(r.get(key)) for (_, key, fmt, *_rest) in columns])
    # Totals row over every matching row, so it stays correct even when the listing is capped.
    data.append([
        "TOTAL" if i == 0 else (_fmt_inr(sum(float(r.get(key) or 0) for r in all_rows)) if fmt is _fmt_inr else "")
        for i, (_, key, fmt, *_rest) in enumerate(columns)
    ])

    # Column-level alignment for the table
    align_map = {"L": "LEFT", "R": "RIGHT", "C": "CENTER"}
    style_cmds = [
        ("BACKGROUND",   (0, 0), (-1, 0), colors.HexColor(HEADER_BG)),
        ("TEXTCOLOR",    (0, 0), (-1, 0), colors.HexColor(HEADER_FG)),
        ("FONTNAME",     (0, 0), (-1, 0), _PDF_FONT_BOLD),
        ("FONTSIZE",     (0, 0), (-1, 0), 8.5),
        ("FONTSIZE",     (0, 1), (-1, -1), 7.5),
        ("GRID",         (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
        ("VALIGN",       (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING",  (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING",   (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING",(0, 0), (-1, -1), 4),
        ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor(ZEBRA_HEX)]),
        ("BACKGROUND",   (0, -1), (-1, -1), colors.HexColor("#E2E8F0")),
        ("FONTNAME",     (0, -1), (-1, -1), _PDF_FONT_BOLD),
    ]
    for col_idx, c in enumerate(columns):
        align = c[3] if len(c) > 3 else "L"
        style_cmds.append(("ALIGN", (col_idx, 0), (col_idx, -1), align_map[align]))

    # Fit the table to the page: size each column to its content (long text wraps) and scale down if the
    # columns together are wider than the printable width, so no column is ever cut off at the page edge.
    from xml.sax.saxutils import escape as _xml_escape
    align_enum = {"L": TA_LEFT, "R": TA_RIGHT, "C": TA_CENTER}
    last_idx = len(data) - 1

    def _para(text, col_idx, size, font, color):
        c = columns[col_idx]
        st = ParagraphStyle(f"cell{col_idx}-{size}-{font}", fontName=font, fontSize=size, leading=size + 2,
                            alignment=align_enum[c[3] if len(c) > 3 else "L"], textColor=color)
        return Paragraph(_xml_escape(str(text)), st)

    natural = []
    for ci in range(len(columns)):
        w = _pdfmetrics.stringWidth(str(data[0][ci]), _PDF_FONT_BOLD, 8.5)
        for ri, row in enumerate(data[1:], start=1):
            font = _PDF_FONT_BOLD if ri == last_idx else _PDF_FONT_REG
            w = max(w, _pdfmetrics.stringWidth(str(row[ci]), font, 7.5))
        natural.append(w + 12)
    # Short columns (ids, dates, amounts) keep their full width; only long text columns may shrink and wrap.
    LONG = 110
    fixed = [w for w in natural if w <= LONG]
    flex_idx = [i for i, w in enumerate(natural) if w > LONG]
    if sum(natural) <= doc.width or not flex_idx:
        col_widths = [w * min(1.0, doc.width / sum(natural)) for w in natural]
    else:
        room = max(doc.width - sum(fixed), 60 * len(flex_idx))
        flex_total = sum(natural[i] for i in flex_idx)
        col_widths = [natural[i] if natural[i] <= LONG else max(60, natural[i] * room / flex_total) for i in range(len(natural))]
        if sum(col_widths) > doc.width:
            col_widths = [w * doc.width / sum(col_widths) for w in col_widths]

    grid = []
    for ri, row in enumerate(data):
        if ri == 0:
            grid.append([_para(v, ci, 8.5, _PDF_FONT_BOLD, colors.HexColor(HEADER_FG)) for ci, v in enumerate(row)])
        elif ri == last_idx:
            grid.append([_para(v, ci, 7.5, _PDF_FONT_BOLD, colors.black) for ci, v in enumerate(row)])
        else:
            grid.append([_para(v, ci, 7.5, _PDF_FONT_REG, colors.black) for ci, v in enumerate(row)])

    tbl = Table(grid, colWidths=col_widths, repeatRows=1)
    tbl.setStyle(TableStyle(style_cmds))
    elements.append(tbl)

    elements.append(Spacer(1, 10))
    elements.append(Paragraph(
        "Computer-generated report. For queries, contact the school accounts office.",
        foot_style,
    ))

    doc.build(elements)
    buf.seek(0)
    return buf


def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


@router.get("/fees/reports/collection/excel")
async def export_collection_excel(
    request: Request,
    duration: str = "today",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    class_name: Optional[str] = None,
    section: Optional[str] = None,
    fee_type: Optional[str] = None,
    fee_component: Optional[str] = None,
    fee_month: Optional[str] = None,
    payment_method: Optional[str] = None,
    student_id: Optional[str] = None,
    academic_year: Optional[str] = None,
):
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    academic_year = await enforce_session_scope(user, request, academic_year, admin_all_sessions=True)
    rows = await _collect_report_rows(
        collected_by=request.query_params.get("collected_by") or None,
        duration=duration, start_date=start_date, end_date=end_date,
        class_name=class_name, section=section, fee_type=fee_type,
        fee_component=fee_component, fee_month=fee_month,
        payment_method=payment_method, student_id=student_id, academic_year=academic_year,
    )
    buf = _build_excel("Fees Collection Report", COLLECTION_EXPORT_COLUMNS, rows)
    filename = f"fees-collection-{_today_str()}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/fees/reports/collection/pdf")
async def export_collection_pdf(
    request: Request,
    duration: str = "today",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    class_name: Optional[str] = None,
    section: Optional[str] = None,
    fee_type: Optional[str] = None,
    fee_component: Optional[str] = None,
    fee_month: Optional[str] = None,
    payment_method: Optional[str] = None,
    student_id: Optional[str] = None,
    academic_year: Optional[str] = None,
):
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    academic_year = await enforce_session_scope(user, request, academic_year, admin_all_sessions=True)
    rows = await _collect_report_rows(
        collected_by=request.query_params.get("collected_by") or None,
        duration=duration, start_date=start_date, end_date=end_date,
        class_name=class_name, section=section, fee_type=fee_type,
        fee_component=fee_component, fee_month=fee_month,
        payment_method=payment_method, student_id=student_id, academic_year=academic_year,
    )
    buf = _build_pdf("Fees Collection Report", COLLECTION_EXPORT_COLUMNS, rows)
    filename = f"fees-collection-{_today_str()}.pdf"
    return StreamingResponse(
        buf, media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/fees/reports/due/excel")
async def export_due_excel(
    request: Request,
    class_name: Optional[str] = None,
    section: Optional[str] = None,
    fee_type: Optional[str] = None,
    fee_component: Optional[str] = None,
    fee_month: Optional[str] = None,
    as_of_date: Optional[str] = None,
    duration: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    student_id: Optional[str] = None,
    academic_year: Optional[str] = None,
    student_status: str = "active",
):
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    rows = await _due_report_rows(
        class_name=class_name, section=section, fee_type=fee_type,
        fee_component=fee_component, fee_month=fee_month,
        as_of_date=as_of_date, duration=duration,
        start_date=start_date, end_date=end_date,
        student_id=student_id, academic_year=academic_year, student_status=student_status,
    )
    buf = _build_excel("Due Fees Report", DUE_EXPORT_COLUMNS, rows)
    filename = f"fees-due-{_today_str()}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/fees/reports/due/pdf")
async def export_due_pdf(
    request: Request,
    class_name: Optional[str] = None,
    section: Optional[str] = None,
    fee_type: Optional[str] = None,
    fee_component: Optional[str] = None,
    fee_month: Optional[str] = None,
    as_of_date: Optional[str] = None,
    duration: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    student_id: Optional[str] = None,
    academic_year: Optional[str] = None,
    student_status: str = "active",
):
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    rows = await _due_report_rows(
        class_name=class_name, section=section, fee_type=fee_type,
        fee_component=fee_component, fee_month=fee_month,
        as_of_date=as_of_date, duration=duration,
        start_date=start_date, end_date=end_date,
        student_id=student_id, academic_year=academic_year, student_status=student_status,
    )
    buf = _build_pdf("Due Fees Report", DUE_EXPORT_COLUMNS, rows)
    filename = f"fees-due-{_today_str()}.pdf"
    return StreamingResponse(
        buf, media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ── Paid Fees / Sibling Discount / Other Discount reports ────────────────────────────────────────────────
# Shown as extra tabs beside Fees Collection and Due Fees. Each has a JSON, Excel and PDF endpoint
# (Admin and Accountant) and shares the filters of the existing reports.

_SIBLING_DISCOUNT_RE = re.compile(r"sibling discount\s*\(rs\.?\s*([\d,]+(?:\.\d+)?)\)", re.I)


def _split_concession(entry: dict):
    """(sibling_amount, other_amount, other_reason) for one fee entry.

    Sibling discounts and admin concessions share the entry's `concession_amount` / `concession_reason`; a
    stacked entry reads "Sibling discount (Rs.300) + Scholarship". The sibling part is read from the reason, so the
    two reports never count the same rupee twice.
    """
    total = round(float(entry.get("concession_amount") or 0), 2)
    if total <= 0:
        return 0.0, 0.0, ""
    reason = (entry.get("concession_reason") or "").strip()
    m = _SIBLING_DISCOUNT_RE.search(reason)
    if m:
        sibling = min(total, float(m.group(1).replace(",", "")))
    elif "sibling" in reason.lower():
        sibling = total          # sibling reason without an amount: the whole concession
    else:
        sibling = 0.0
    other_reason = _SIBLING_DISCOUNT_RE.sub("", reason)
    other_reason = re.sub(r"^[\s+]+|[\s+]+$", "", other_reason)
    if other_reason.lower().startswith("sibling"):
        other_reason = ""
    other = round(total - sibling, 2)
    if entry.get("concession_category_sibling") and other > 0:
        # an admin concession filed under a "counts as sibling" category is reported with the sibling discounts
        sibling, other = round(sibling + other, 2), 0.0
    return round(sibling, 2), other, other_reason


def _applied_on(entry: dict):
    """(date, basis) a concession was put on a fee entry.

    New concessions carry `concession_applied_at`. Older entries do not: for those the only stored timestamp is when the
    fee entry itself was created (at admission for a sibling discount), reported as basis "fee created"."""
    at = entry.get("concession_applied_at")
    if at:
        return str(at)[:10], "recorded"
    created = entry.get("created_at")
    return (str(created)[:10], "fee created") if created else ("", "")


def _rpt_norm(v: Optional[str]) -> str:
    if not v:
        return ""
    s = str(v).strip().lower()
    return s[6:].strip() if s.startswith("class ") else s


def _rpt_class_section(s: dict) -> str:
    return f"{s.get('class_name', '')}{(' (' + s.get('section') + ')') if s.get('section') else ''}"


def _rpt_student_ok(s: dict, class_name, section) -> bool:
    if class_name and _rpt_norm(s.get("class_name")) != _rpt_norm(class_name):
        return False
    if section and _rpt_norm(s.get("section")) != _rpt_norm(section):
        return False
    return True


_REPORT_STUDENT_FIELDS = {"_id": 0, "student_id": 1, "first_name": 1, "last_name": 1, "class_name": 1, "section": 1,
                          "admission_number": 1, "parent_id": 1, "parent_email": 1, "sibling_student_id": 1}


def _payment_date_query(duration, start_date, end_date) -> dict:
    if duration == "all_time":
        return {}
    range_start, range_end = _duration_range(duration, start_date, end_date)
    try:
        from datetime import timedelta as _td
        end_excl = (datetime.strptime(range_end, "%Y-%m-%d").date() + _td(days=1)).isoformat()
    except Exception:
        end_excl = range_end + "T99"
    return {"payment_date": {"$gte": range_start, "$lt": end_excl}}


def _payment_mode_text(p: dict) -> str:
    label = _payment_mode_label(p.get("payment_method"))
    parts = _split_parts(p.get("split_payments"))
    if parts:
        label += " (" + " + ".join(f"{lbl} {amt:,.2f}" for lbl, amt in parts) + ")"
    return label


def _collector_filter(value):
    """`collected_by` from a report: one user id, or several separated by commas (everyone of a role) -> a Mongo match value."""
    ids = [x.strip() for x in str(value or "").split(",") if x.strip()]
    if not ids:
        return None
    return ids[0] if len(ids) == 1 else {"$in": ids}


async def _collector_display_names(ids) -> dict:
    """user_id -> the name of the person who collected, as a report shows it: the same name a receipt prints (their employee name),
    else the account name, else the e-mail, else the stored value. Two people who would show the same name get their e-mail added,
    so several accountants or admins can always be told apart."""
    ids = [i for i in set(ids) if i]
    if not ids:
        return {}
    users = {u["user_id"]: u for u in await db.users.find({"user_id": {"$in": ids}}, {"_id": 0, "user_id": 1, "name": 1, "email": 1}).to_list(10000)}
    emps = {e["user_id"]: e for e in await db.employees.find({"user_id": {"$in": ids}}, {"_id": 0, "user_id": 1, "first_name": 1, "last_name": 1}).to_list(10000)}
    out = {}
    for i in ids:
        e, u = emps.get(i), users.get(i) or {}
        full = f"{(e or {}).get('first_name', '')} {(e or {}).get('last_name', '')}".strip()
        out[i] = full or u.get("name") or u.get("email") or i
    seen: dict = {}
    for i, n in out.items():
        seen.setdefault(n.lower(), []).append(i)
    for n, same in seen.items():
        if len(same) > 1:
            for i in same:
                em = (users.get(i) or {}).get("email")
                if em:
                    out[i] = f"{out[i]} ({em})"
    return out


def _category_label(e: dict) -> str:
    comp = e.get("fee_component")
    if comp and comp in _COMPONENT_LABELS:
        return _COMPONENT_LABELS[comp]
    return (comp or e.get("fee_type") or "Fees").replace("_", " ").title()


async def _paid_report_rows(duration="all_time", start_date=None, end_date=None, class_name=None, section=None,
                            fee_component=None, fee_month=None, payment_method=None, student_id=None,
                            academic_year=None, **_ignored) -> list:
    """Paid Fees: one row per fee head settled by a payment, so every receipt can be traced line by line."""
    pay_query: dict = _payment_date_query(duration, start_date, end_date)
    if academic_year:
        pay_query["academic_year"] = academic_year
    if payment_method:
        pay_query["payment_method"] = _payment_method_filter(payment_method)
    if student_id:
        pay_query["student_id"] = student_id
    payments = await db.fee_payments.find(pay_query, {"_id": 0}).sort("payment_date", -1).to_list(50000)
    if not payments:
        return []

    ids = list({i for p in payments for i in (p.get("installment_ids") or []) if i})
    entries = await db.student_ledger.find({"ledger_id": {"$in": ids}}, {"_id": 0}).to_list(200000) if ids else []
    by_id = {e["ledger_id"]: e for e in entries}
    students = await db.students.find({"student_id": {"$in": list({p["student_id"] for p in payments})}},
                                      _REPORT_STUDENT_FIELDS).to_list(50000)
    smap = {s["student_id"]: s for s in students}

    rows = []
    for p in payments:
        s = smap.get(p["student_id"]) or {}
        if not _rpt_student_ok(s, class_name, section):
            continue
        linked = [by_id[i] for i in (p.get("installment_ids") or []) if i in by_id]
        if fee_component:
            linked = [e for e in linked if e.get("fee_component") == fee_component]
        if fee_month:
            linked = [e for e in linked if (e.get("due_date") or "")[5:7] == fee_month]
        if (fee_component or fee_month) and not linked:
            continue
        base = {
            "payment_id": p.get("payment_id"),
            "admission_number": s.get("admission_number", ""),
            "student_name": f"{s.get('first_name', '')} {s.get('last_name', '')}".strip(),
            "class_section": _rpt_class_section(s),
            "receipt_number": p.get("receipt_number", ""),
            "payment_date": str(p.get("payment_date", ""))[:10],
            "payment_mode": _payment_mode_text(p),
        }
        if not linked:
            rows.append({**base, "fee_head": "Fees", "paid_amount": round(float(p.get("amount", 0)), 2),
                         "discount_amount": 0.0, "discount_reason": ""})
            continue
        for e in sorted(linked, key=lambda x: x.get("due_date") or ""):
            allocs = e.get("payment_allocations") or []
            # A discount belongs to the fee, not to each instalment: show it once, on the first payment.
            first_payment = (allocs[0].get("payment_id") if allocs else None)
            shows_discount = first_payment in (None, p.get("payment_id"))
            rows.append({
                **base,
                "fee_head": (e.get("description") or _category_label(e)).replace(" (seeded due)", ""),
                "paid_amount": _collected_by_payment(e, p.get("payment_id")),
                "discount_amount": round(float(e.get("concession_amount") or 0), 2) if shows_discount else 0.0,
                "discount_reason": (e.get("concession_reason") or "") if shows_discount else "",
            })
    return rows


async def _sibling_report_rows(duration="all_time", start_date=None, end_date=None, class_name=None, section=None,
                               student_id=None, academic_year=None, **_ignored) -> list:
    """Sibling Discount: one row per student, from the sibling discount on their fee entries.

    The date range applies to the date the discount was applied (see `_applied_on`); an entry with no recorded
    application date falls back to when the fee entry was created, and the row says so."""
    q: dict = {"concession_amount": {"$gt": 0},
               "$or": [{"concession_reason": {"$regex": "sibling", "$options": "i"}}, {"concession_category_sibling": True}]}
    if academic_year:
        q["academic_year"] = academic_year
    if student_id:
        q["student_id"] = student_id
    entries = await db.student_ledger.find(q, {"_id": 0}).to_list(200000)
    if duration != "all_time":
        rs, re_ = _duration_range(duration, start_date, end_date)
        entries = [e for e in entries if (lambda d: d and rs <= d <= re_)(_applied_on(e)[0])]
    if not entries:
        return []
    students = await db.students.find({"student_id": {"$in": list({e["student_id"] for e in entries})}},
                                      _REPORT_STUDENT_FIELDS).to_list(50000)
    smap = {s["student_id"]: s for s in students}

    # Siblings: the recorded sibling when there is one, otherwise the other students on the same parent.
    parent_ids = list({s["parent_id"] for s in students if s.get("parent_id")})
    parent_emails = list({s["parent_email"] for s in students if s.get("parent_email")})
    sibling_ids = list({s["sibling_student_id"] for s in students if s.get("sibling_student_id")})
    or_q = [{"parent_id": {"$in": parent_ids}}] if parent_ids else []
    or_q += [{"parent_email": {"$in": parent_emails}}] if parent_emails else []
    or_q += [{"student_id": {"$in": sibling_ids}}] if sibling_ids else []
    pool = await db.students.find({"$or": or_q}, _REPORT_STUDENT_FIELDS).to_list(50000) if or_q else []
    by_sid = {s["student_id"]: s for s in pool}

    def siblings_of(s: dict) -> list:
        if s.get("sibling_student_id") and s["sibling_student_id"] in by_sid:
            return [by_sid[s["sibling_student_id"]]]
        out = []
        for o in pool:
            if o["student_id"] == s["student_id"]:
                continue
            if (s.get("parent_id") and o.get("parent_id") == s["parent_id"]) or \
               (s.get("parent_email") and o.get("parent_email") == s["parent_email"]):
                out.append(o)
        return out

    per: dict = {}
    for e in entries:
        s = smap.get(e["student_id"])
        if not s or not _rpt_student_ok(s, class_name, section):
            continue
        sibling_amt, _other, _r = _split_concession(e)
        if sibling_amt <= 0:
            continue
        row = per.setdefault(e["student_id"], {
            "admission_number": s.get("admission_number", ""),
            "student_name": f"{s.get('first_name', '')} {s.get('last_name', '')}".strip(),
            "class_section": _rpt_class_section(s),
            "sibling_details": "; ".join(
                f"{o.get('first_name', '')} {o.get('last_name', '')}".strip()
                + f" ({o.get('admission_number', '')}, {_rpt_class_section(o)})" for o in siblings_of(s)) or "—",
            "admission_discount": 0.0, "tuition_discount": 0.0, "other_discount": 0.0, "total_sibling_discount": 0.0,
            "applied_date": "", "date_basis": "recorded",
        })
        d, basis = _applied_on(e)
        if d and (not row["applied_date"] or d < row["applied_date"]):
            row["applied_date"] = d
        if basis != "recorded":
            row["date_basis"] = basis
        comp = e.get("fee_component")
        key = "admission_discount" if comp == "admission" else "tuition_discount" if comp == "tuition" else "other_discount"
        row[key] += sibling_amt
        row["total_sibling_discount"] += sibling_amt
    rows = list(per.values())
    for r in rows:
        for k in ("admission_discount", "tuition_discount", "other_discount", "total_sibling_discount"):
            r[k] = round(r[k], 2)
    rows.sort(key=lambda r: r["student_name"])
    return rows


async def _other_discount_rows(duration="all_time", start_date=None, end_date=None, class_name=None, section=None,
                               student_id=None, academic_year=None, category=None, **_ignored) -> list:
    """Other Discount: admin concessions (everything except the sibling discount), one row per student, reason and category.

    The date range applies to the date the concession was applied: stored on the fee entry for new concessions, and read
    from the concession's audit log for older ones. Who applied it comes from the audit log."""
    q: dict = {"concession_amount": {"$gt": 0}}
    if academic_year:
        q["academic_year"] = academic_year
    if student_id:
        q["student_id"] = student_id
    entries = await db.student_ledger.find(q, {"_id": 0}).to_list(200000)
    groups: dict = {}
    for e in entries:
        _sib, other, reason = _split_concession(e)
        if other <= 0:
            continue
        cat_name = (e.get("concession_category") or "").strip()
        g = groups.setdefault((e["student_id"], reason or "Concession", cat_name), {"amount": 0.0, "entries": 0, "applied": ""})
        g["amount"] += other
        g["entries"] += 1
        at = e.get("concession_applied_at")
        if at and (not g["applied"] or str(at)[:10] < g["applied"]):
            g["applied"] = str(at)[:10]
    if not groups:
        return []
    if category:
        want = "" if category.strip().lower() in ("none", "uncategorised", "not categorised") else category.strip().lower()
        groups = {k: v for k, v in groups.items() if k[2].lower() == want}
        if not groups:
            return []
    sids = list({k[0] for k in groups})
    students = await db.students.find({"student_id": {"$in": sids}}, _REPORT_STUDENT_FIELDS).to_list(50000)
    smap = {s["student_id"]: s for s in students}
    logs = await db.audit_logs.find({"entity_type": "concession", "action": "apply_concession", "entity_id": {"$in": sids}},
                                    {"_id": 0}).sort("created_at", -1).to_list(50000)
    logs_by_student: dict = {}
    for lg in logs:
        logs_by_student.setdefault(lg["entity_id"], []).append(lg)

    rs = re_ = None
    if duration != "all_time":
        rs, re_ = _duration_range(duration, start_date, end_date)

    rows = []
    for (sid, reason, cat_name), g in groups.items():
        s = smap.get(sid)
        if not s or not _rpt_student_ok(s, class_name, section):
            continue
        cands = logs_by_student.get(sid, [])
        log = next((x for x in cands if (x.get("changes", {}).get("reason") or "").strip().lower() == reason.lower()),
                   cands[0] if cands else None)
        applied_date = g["applied"] or (str(log.get("created_at", ""))[:10] if log else "")
        if rs and not (applied_date and rs <= applied_date <= re_):
            continue          # date filter: only concessions with a known application date inside the range
        pct = (log or {}).get("changes", {}).get("percent")
        rows.append({
            "admission_number": s.get("admission_number", ""),
            "student_name": f"{s.get('first_name', '')} {s.get('last_name', '')}".strip(),
            "class_section": _rpt_class_section(s),
            "category": cat_name or "Not categorised",
            "rate": f"{float(pct):g}%" if pct not in (None, "") else "—",
            "amount": round(g["amount"], 2),
            "reason": reason,
            "applied_by": (log or {}).get("performed_by_name") or (log or {}).get("performed_by") or "—",
            "applied_date": applied_date,
        })
    rows.sort(key=lambda r: (r["student_name"], r["reason"]))
    return rows


PAID_EXPORT_COLUMNS = [
    ("Admission No",    "admission_number", _fmt_str,  "L"),
    ("Student Name",    "student_name",     _fmt_str,  "L"),
    ("Class (Section)", "class_section",    _fmt_str,  "L"),
    ("Fee Head",        "fee_head",         _fmt_str,  "L"),
    ("Receipt No",      "receipt_number",   _fmt_str,  "L"),
    ("Payment Date",    "payment_date",     _fmt_date, "C"),
    ("Mode",            "payment_mode",     _fmt_str,  "L"),
    ("Paid (Rs.)",      "paid_amount",      _fmt_inr,  "R"),
    ("Discount (Rs.)",  "discount_amount",  _fmt_inr,  "R"),
    ("Discount Reason", "discount_reason",  _fmt_str,  "L"),
]
SIBLING_EXPORT_COLUMNS = [
    ("Admission No",              "admission_number",       _fmt_str, "L"),
    ("Student Name",              "student_name",           _fmt_str, "L"),
    ("Class (Section)",           "class_section",          _fmt_str, "L"),
    ("Sibling Details",           "sibling_details",        _fmt_str, "L"),
    ("Admission Disc. (Rs.)",     "admission_discount",     _fmt_inr, "R"),
    ("Tuition Disc. (Rs.)",       "tuition_discount",       _fmt_inr, "R"),
    ("Other Fees Disc. (Rs.)",    "other_discount",         _fmt_inr, "R"),
    ("Total Sibling Disc. (Rs.)", "total_sibling_discount", _fmt_inr, "R"),
    ("Applied Date",              "applied_date",           _fmt_date, "C"),
]
OTHER_EXPORT_COLUMNS = [
    ("Admission No",    "admission_number", _fmt_str,  "L"),
    ("Student Name",    "student_name",     _fmt_str,  "L"),
    ("Class (Section)", "class_section",    _fmt_str,  "L"),
    ("Category",        "category",         _fmt_str,  "L"),
    ("Rate",            "rate",             _fmt_str,  "C"),
    ("Amount (Rs.)",    "amount",           _fmt_inr,  "R"),
    ("Reason",          "reason",           _fmt_str,  "L"),
    ("Applied By",      "applied_by",       _fmt_str,  "L"),
    ("Applied Date",    "applied_date",     _fmt_date, "C"),
]


def _add_report_routes(slug: str, title: str, columns: list, rows_fn, file_prefix: str, title_fn=None):
    """JSON + Excel + PDF endpoints for one report, all sharing the same query parameters."""
    async def _rows(request: Request, params: dict):
        user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
        params["academic_year"] = await enforce_session_scope(user, request, params.get("academic_year"), admin_all_sessions=True)
        # Filters only some reports use (Collect By, Group By, Payment Status): passed on only when the caller sent them, so the
        # other reports are untouched.
        for extra in ("collected_by", "group_by", "payment_status"):
            if request.query_params.get(extra):
                params[extra] = request.query_params.get(extra)
        return await rows_fn(**params)

    async def json_ep(request: Request, duration: str = "all_time", start_date: Optional[str] = None,
                      end_date: Optional[str] = None, class_name: Optional[str] = None, section: Optional[str] = None,
                      fee_component: Optional[str] = None, fee_month: Optional[str] = None,
                      payment_method: Optional[str] = None, student_id: Optional[str] = None,
                      academic_year: Optional[str] = None, category: Optional[str] = None, student_status: str = "active", balance: str = "owing", as_of_date: Optional[str] = None, status: Optional[str] = None, designation: Optional[str] = None):
        return await _rows(request, dict(duration=duration, start_date=start_date, end_date=end_date, class_name=class_name,
                                         section=section, fee_component=fee_component, fee_month=fee_month,
                                         payment_method=payment_method, student_id=student_id, academic_year=academic_year,
                                         category=category, student_status=student_status, balance=balance,
                                         as_of_date=as_of_date, status=status, designation=designation))

    async def excel_ep(request: Request, duration: str = "all_time", start_date: Optional[str] = None,
                       end_date: Optional[str] = None, class_name: Optional[str] = None, section: Optional[str] = None,
                       fee_component: Optional[str] = None, fee_month: Optional[str] = None,
                       payment_method: Optional[str] = None, student_id: Optional[str] = None,
                       academic_year: Optional[str] = None, category: Optional[str] = None, student_status: str = "active", balance: str = "owing", as_of_date: Optional[str] = None, status: Optional[str] = None, designation: Optional[str] = None):
        rows = await _rows(request, dict(duration=duration, start_date=start_date, end_date=end_date, class_name=class_name,
                                         section=section, fee_component=fee_component, fee_month=fee_month,
                                         payment_method=payment_method, student_id=student_id, academic_year=academic_year,
                                         category=category, student_status=student_status, balance=balance,
                                         as_of_date=as_of_date, status=status, designation=designation))
        return StreamingResponse(
            _build_excel(title_fn(title, rows) if title_fn else title, columns, rows),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename={file_prefix}-{_today_str()}.xlsx"})

    async def pdf_ep(request: Request, duration: str = "all_time", start_date: Optional[str] = None,
                     end_date: Optional[str] = None, class_name: Optional[str] = None, section: Optional[str] = None,
                     fee_component: Optional[str] = None, fee_month: Optional[str] = None,
                     payment_method: Optional[str] = None, student_id: Optional[str] = None,
                     academic_year: Optional[str] = None, category: Optional[str] = None, student_status: str = "active", balance: str = "owing", as_of_date: Optional[str] = None, status: Optional[str] = None, designation: Optional[str] = None):
        rows = await _rows(request, dict(duration=duration, start_date=start_date, end_date=end_date, class_name=class_name,
                                         section=section, fee_component=fee_component, fee_month=fee_month,
                                         payment_method=payment_method, student_id=student_id, academic_year=academic_year,
                                         category=category, student_status=student_status, balance=balance,
                                         as_of_date=as_of_date, status=status, designation=designation))
        return StreamingResponse(
            _build_pdf(title_fn(title, rows) if title_fn else title, columns, rows), media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename={file_prefix}-{_today_str()}.pdf"})

    router.add_api_route(f"/fees/reports/{slug}", json_ep, methods=["GET"], name=f"report_{slug}")
    router.add_api_route(f"/fees/reports/{slug}/excel", excel_ep, methods=["GET"], name=f"report_{slug}_excel")
    router.add_api_route(f"/fees/reports/{slug}/pdf", pdf_ep, methods=["GET"], name=f"report_{slug}_pdf")



from routes import fees_reports_extra as _fees_reports_extra  # noqa: E402,F401  (registers the extra report routes on import)


# ── Daily fine: settings and waiver ──────────────────────────────────────────────────────────────

@router.post("/fees/fine/waive")
async def waive_fine(request: Request):
    """Admin only. Waive all or part of the fine on one fee; a reason is mandatory."""
    user = await require_roles(UserRole.ADMIN)(request)
    body = await request.json()
    ledger_id = body.get("ledger_id")
    reason = (body.get("reason") or "").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="Enter a reason for waiving the fine.")
    entry = await db.student_ledger.find_one({"ledger_id": ledger_id}, {"_id": 0})
    if not entry:
        raise HTTPException(status_code=404, detail="Fee entry not found")
    current_fine = float(entry.get("late_fee_applied", 0) or 0)
    if current_fine <= 0:
        raise HTTPException(status_code=400, detail="This fee has no fine to waive.")
    try:
        amount = float(body["amount"]) if body.get("amount") not in (None, "") else current_fine
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Enter the amount to waive as a number.")
    if amount <= 0 or amount > current_fine + 0.005:
        raise HTTPException(status_code=400, detail=f"Enter an amount between 0 and the current fine (Rs.{current_fine:.2f}).")
    amount = min(amount, current_fine)
    accrued = float(entry.get("fine_accrued", current_fine) or 0)
    waived = round(float(entry.get("fine_waived", 0) or 0) + amount, 2)
    fine = round(max(accrued - waived, 0), 2)
    net = round(float(entry["gross_amount"]) - float(entry.get("concession_amount", 0) or 0) + fine, 2)
    paid = float(entry.get("amount_paid", 0) or 0)
    remaining = round(net - paid, 2)
    upd = {"fine_accrued": accrued, "fine_waived": waived, "late_fee_applied": fine,
           "net_amount": net, "remaining_balance": max(remaining, 0)}
    if remaining <= 0.005 and paid > 0:
        upd["status"] = "paid"
    waivers = list(entry.get("fine_waivers") or [])
    waivers.append({"amount": amount, "reason": reason, "by": user.get("email"), "at": now_iso()})
    upd["fine_waivers"] = waivers
    await db.student_ledger.update_one({"ledger_id": ledger_id}, {"$set": upd})
    await create_audit_log("student_ledger", ledger_id, "fine_waiver", {
        "amount": amount, "reason": reason, "fine_before": current_fine, "fine_after": fine}, user)
    return {"message": f"Waived Rs.{amount:.2f} of the fine.", "fine": fine, "remaining_balance": max(remaining, 0)}
