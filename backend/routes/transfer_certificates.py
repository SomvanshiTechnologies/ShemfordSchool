"""Transfer Certificate (T.C.): issue, list, print as PDF, cancel.

Rules confirmed by the school
  * numbered automatically and sequentially per session: TC/SFSK/27-28/001
  * only an admin can issue or cancel one (an accountant can look at and print them)
  * issuing is blocked while fees that have fallen due are unpaid; an admin can override, with a reason
    (the certificate then says the dues were outstanding instead of claiming they were paid)
  * issuing marks the student Inactive (the same soft deactivation as the Students page, so no record is deleted)
  * one active T.C. per student; cancelling frees the student for a new one
The printed certificate follows the school's own format (TC.docx); every printed value is frozen on the record at issue time.
"""
import io
import re
import uuid
from datetime import datetime, timezone, date
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

from auth_utils import create_audit_log, require_roles
from database import db
from models import UserRole

router = APIRouter()

TC_PREFIX = "TC/SFSK"
OPEN_STATUSES = ["pending", "overdue", "partially_paid"]
_ROMAN = {1: "I", 2: "II", 3: "III", 4: "IV", 5: "V", 6: "VI", 7: "VII", 8: "VIII", 9: "IX", 10: "X", 11: "XI", 12: "XII"}


# ── helpers ───────────────────────────────────────────────────────────────────────────────────────

def session_of(d: date) -> str:
    """Academic session (April to March) a date falls in, e.g. 2027-2028."""
    y = d.year if d.month >= 4 else d.year - 1
    return f"{y}-{y + 1}"


def session_short(session: str) -> str:
    a, b = session.split("-")
    return f"{a[-2:]}-{b[-2:]}"


def roman_grade(class_name: Optional[str]) -> str:
    """'5th' -> 'V', 'Class 10' -> 'X', 'Nursery' -> 'NURSERY'."""
    raw = str(class_name or "").strip()
    m = re.search(r"\d+", raw)
    if m and int(m.group()) in _ROMAN:
        return _ROMAN[int(m.group())]
    return raw.upper().replace("CLASS", "").strip() or "—"


def _d(v) -> str:
    """YYYY-MM-DD -> DD-MM-YYYY."""
    s = str(v or "")[:10]
    return f"{s[8:10]}-{s[5:7]}-{s[0:4]}" if len(s) == 10 and s[4] == "-" else s


def _pronouns(gender: Optional[str]) -> dict:
    g = (gender or "").strip().lower()
    if g in ("male", "m", "boy"):
        return {"He": "He", "his": "his", "His": "His", "noun": "BOY"}
    if g in ("female", "f", "girl"):
        return {"He": "She", "his": "her", "His": "Her", "noun": "GIRL"}
    return {"He": "He/She", "his": "his/her", "His": "His/Her", "noun": "STUDENT"}


async def _outstanding_dues(student_id: str, up_to: str) -> dict:
    """Fees that have already fallen due and are still unpaid (fees for future months are not 'dues' yet)."""
    items, total = [], 0.0
    async for e in db.student_ledger.find(
            {"student_id": student_id, "status": {"$in": OPEN_STATUSES}, "due_date": {"$lte": up_to}}, {"_id": 0}):
        rem = float(e.get("remaining_balance") if e.get("remaining_balance") is not None
                    else float(e.get("net_amount") or 0) - float(e.get("amount_paid") or 0))
        if rem > 0.004:
            total += rem
            items.append({"description": (e.get("description") or e.get("fee_component") or "Fee").replace(" (seeded due)", ""),
                          "due_date": e.get("due_date"), "amount": round(rem, 2)})
    return {"total": round(total, 2), "items": items}


async def _first_grade(student: dict) -> str:
    """Class the student was admitted into: the earliest session record, else the current class."""
    first = await db.student_session_history.find_one({"student_id": student["student_id"]}, {"_id": 0, "promoted_from": 1, "class_name": 1},
                                                      sort=[("recorded_at", 1)])
    if first:
        return roman_grade(first.get("promoted_from") or first.get("class_name"))
    return roman_grade(student.get("class_name"))


def _full_name(s: dict) -> str:
    return f"{s.get('first_name', '')} {s.get('last_name', '')}".strip()


# ── routes ────────────────────────────────────────────────────────────────────────────────────────

@router.get("/tc/defaults/{student_id}")
async def tc_defaults(student_id: str, request: Request):
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    s = await db.students.find_one({"student_id": student_id}, {"_id": 0})
    if not s:
        raise HTTPException(status_code=404, detail="Student not found")
    today = date.today().isoformat()
    p = _pronouns(s.get("gender"))
    active = await db.tc_certificates.find_one({"student_id": student_id, "status": "issued"}, {"_id": 0})
    dues = await _outstanding_dues(student_id, today)
    return {
        "student_id": student_id, "student_name": _full_name(s), "admission_number": s.get("admission_number", ""),
        "gender": s.get("gender"), "date_of_birth": s.get("date_of_birth"),
        "father_name": s.get("parent_name") or "", "mother_name": s.get("mother_name") or "",
        "nationality": "INDIAN", "category": "GEN",
        "admission_date": s.get("admission_date"), "admitted_grade": await _first_grade(s),
        "leaving_date": today, "leaving_grade": roman_grade(s.get("class_name")),
        "conduct": "GOOD MORAL CHARACTER", "promoted_from": "", "promoted_to": "",
        "remarks": f"IS A QUICK LEARNER AND AN INTELLIGENT {p['noun']}.", "attendance": "REGULAR",
        "prepared_by": "CLASS TEACHER", "issue_date": today,
        "dues": dues, "active_certificate": active, "is_active": s.get("is_active", True),
    }


def _clean(v, maxlen=200) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:maxlen]


@router.post("/tc")
async def issue_tc(request: Request):
    user = await require_roles(UserRole.ADMIN)(request)
    body = await request.json()
    student_id = body.get("student_id")
    s = await db.students.find_one({"student_id": student_id}, {"_id": 0})
    if not s:
        raise HTTPException(status_code=404, detail="Student not found")
    if await db.tc_certificates.find_one({"student_id": student_id, "status": "issued"}, {"_id": 1}):
        raise HTTPException(status_code=409, detail="A Transfer Certificate is already issued for this student. Cancel it first to issue another.")

    issue_date = _clean(body.get("issue_date"), 10) or date.today().isoformat()
    leaving_date = _clean(body.get("leaving_date"), 10) or issue_date
    try:
        issue_d = datetime.strptime(issue_date, "%Y-%m-%d").date()
        datetime.strptime(leaving_date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="Enter the dates as valid dates.")
    required = {"father_name": "Father's name", "nationality": "Nationality", "category": "Caste category",
                "admitted_grade": "Grade admitted in", "leaving_grade": "Grade left from"}
    for k, label in required.items():
        if not _clean(body.get(k)):
            raise HTTPException(status_code=400, detail=f"{label} is required.")

    dues = await _outstanding_dues(student_id, leaving_date if leaving_date > issue_date else issue_date)
    override = bool(body.get("override_dues"))
    reason = _clean(body.get("override_reason"), 300)
    if dues["total"] > 0:
        if not override:
            raise HTTPException(status_code=409, detail=f"Fees of Rs.{dues['total']:,.2f} are outstanding for this student. "
                                "Clear them, or issue with an admin override and a reason.")
        if not reason:
            raise HTTPException(status_code=400, detail="Enter the reason for issuing with fees outstanding.")

    session = session_of(issue_d)
    counter = await db.counters.find_one_and_update({"_id": f"tc_{session}"}, {"$inc": {"seq": 1}}, upsert=True, return_document=True)
    tc_number = f"{TC_PREFIX}/{session_short(session)}/{str(counter['seq']).zfill(3)}"

    doc = {
        "tc_id": f"tc_{uuid.uuid4().hex[:12]}", "tc_number": tc_number, "session": session, "status": "issued",
        "student_id": student_id, "student_name": _full_name(s), "admission_number": s.get("admission_number", ""),
        "gender": s.get("gender"), "date_of_birth": s.get("date_of_birth"),
        "father_name": _clean(body.get("father_name")), "mother_name": _clean(body.get("mother_name")),
        "nationality": _clean(body.get("nationality"), 40).upper(), "category": _clean(body.get("category"), 40).upper(),
        "admission_date": _clean(body.get("admission_date"), 10) or s.get("admission_date"),
        "admitted_grade": _clean(body.get("admitted_grade"), 30).upper(), "leaving_date": leaving_date,
        "leaving_grade": _clean(body.get("leaving_grade"), 30).upper(),
        "conduct": _clean(body.get("conduct"), 80).upper() or "GOOD MORAL CHARACTER",
        "promoted_from": _clean(body.get("promoted_from"), 30).upper(), "promoted_to": _clean(body.get("promoted_to"), 30).upper(),
        "remarks": _clean(body.get("remarks"), 200).upper(), "attendance": _clean(body.get("attendance"), 40).upper() or "REGULAR",
        "prepared_by": _clean(body.get("prepared_by"), 40).upper() or "CLASS TEACHER", "issue_date": issue_date,
        "dues_cleared": dues["total"] <= 0, "dues_outstanding": dues["total"], "dues_override_reason": reason if dues["total"] > 0 else "",
        "issued_by": user.get("user_id"), "issued_by_name": user.get("name") or user.get("email"),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await db.tc_certificates.insert_one(dict(doc))

    # The student leaves: soft-deactivate exactly like the Students page does (records are kept; the login is closed).
    if s.get("is_active", True):
        now = datetime.now(timezone.utc).isoformat()
        await db.students.update_one({"student_id": student_id}, {"$set": {"is_active": False, "deactivated_at": now}})
        for q in ({"email": s["email"], "role": "student"} if s.get("email") else None, {"user_id": s["user_id"]} if s.get("user_id") else None):
            if q:
                await db.users.update_one(q, {"$set": {"is_active": False}})
        await create_audit_log("student", student_id, "deactivate", {"name": doc["student_name"], "reason": f"Transfer Certificate {tc_number}"}, user)
    await create_audit_log("transfer_certificate", doc["tc_id"], "issue", {
        "tc_number": tc_number, "student_id": student_id, "dues_outstanding": dues["total"], "override_reason": doc["dues_override_reason"]}, user)
    doc.pop("_id", None)
    return doc


@router.get("/tc")
async def list_tcs(request: Request, student_id: Optional[str] = None, status: Optional[str] = None):
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    q = {}
    if student_id:
        q["student_id"] = student_id
    if status:
        q["status"] = status
    return await db.tc_certificates.find(q, {"_id": 0}).sort("created_at", -1).to_list(500)


@router.post("/tc/{tc_id}/cancel")
async def cancel_tc(tc_id: str, request: Request):
    user = await require_roles(UserRole.ADMIN)(request)
    body = await request.json()
    reason = _clean(body.get("reason"), 300)
    if not reason:
        raise HTTPException(status_code=400, detail="Enter the reason for cancelling this Transfer Certificate.")
    tc = await db.tc_certificates.find_one({"tc_id": tc_id}, {"_id": 0})
    if not tc:
        raise HTTPException(status_code=404, detail="Transfer Certificate not found")
    if tc.get("status") != "issued":
        raise HTTPException(status_code=400, detail="This Transfer Certificate is already cancelled.")
    await db.tc_certificates.update_one({"tc_id": tc_id}, {"$set": {
        "status": "cancelled", "cancelled_at": datetime.now(timezone.utc).isoformat(), "cancelled_by": user.get("user_id"),
        "cancel_reason": reason}})
    await create_audit_log("transfer_certificate", tc_id, "cancel", {"tc_number": tc["tc_number"], "reason": reason}, user)
    return {"message": f"{tc['tc_number']} cancelled. The student stays inactive; reactivate them from the Students page if needed."}


# ── PDF (the school's TC.docx format) ─────────────────────────────────────────────────────────────

def build_tc_pdf(tc: dict, duplicate_no: int = 0) -> io.BytesIO:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=2.54 * cm, rightMargin=2.54 * cm, topMargin=2.54 * cm, bottomMargin=2.0 * cm,
                            title=f"Transfer Certificate {tc['tc_number']}")
    base = ParagraphStyle("b", fontName="Helvetica", fontSize=12, leading=16, alignment=TA_JUSTIFY)
    wide = ParagraphStyle("w", parent=base, leading=30)                    # the template double-spaces the main sentence
    title = ParagraphStyle("t", parent=base, fontName="Helvetica-Bold", fontSize=14, alignment=TA_CENTER, leading=18)
    p = _pronouns(tc.get("gender"))
    e = lambda v: escape(str(v or ""))                                      # noqa: E731
    bu = lambda v: f"<b><u>{e(v)}</u></b>"                                   # noqa: E731  (values are printed bold + underlined)
    dash = "–"

    story = [Paragraph("TRANSFER CERTIFICATE", title),
             HRFlowable(width="100%", thickness=0.8, color=colors.black, spaceBefore=2, spaceAfter=10)]
    head = Table([[Paragraph(f"<b>Certificate No: &nbsp;&nbsp;{e(tc['tc_number'])}</b>", ParagraphStyle("l", parent=base, alignment=0)),
                   Paragraph(f"<b>Admission No: {e(tc.get('admission_number'))}</b>", ParagraphStyle("r", parent=base, alignment=2))]],
                 colWidths=["60%", "40%"])
    head.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story += [head, Spacer(1, 14)]

    story += [Paragraph(f"This is to certify that {dash} {bu(tc['student_name'])}", base), Spacer(1, 12),
              Paragraph(f"Father’s Name {dash} {bu(tc.get('father_name'))}", base), Spacer(1, 12)]
    mother = tc.get("mother_name") or "____________________"
    story += [Paragraph(
        f"Mother’s Name {dash} {bu(mother) if tc.get('mother_name') else e(mother)}, belongs to <b>{e(tc.get('nationality'))}</b> (Nationality) "
        f"<b>{e(tc.get('category'))}</b> CASTE Category (General/Schedule Caste/Tribe) was admitted to this school on "
        f"{bu(_d(tc.get('admission_date')))} in Grade {dash} <b>{e(tc.get('admitted_grade'))}</b>, and left the school on "
        f"{bu(_d(tc.get('leaving_date')))} from Grade {dash} <b>{e(tc.get('leaving_grade'))}</b>. {p['His']} date of birth according to the "
        f"School Admission Register is {bu(_d(tc.get('date_of_birth')))}.", wide)]
    story += [Paragraph(f"{p['He']} bears {bu(tc.get('conduct'))}.", base), Spacer(1, 12)]
    if tc.get("dues_cleared", True):
        story.append(Paragraph(f"All the fee dues to this school on {p['his']} account have been paid.", base))
    else:
        story.append(Paragraph(f"Fee dues of Rs. {tc.get('dues_outstanding', 0):,.2f} to this school on {p['his']} account were outstanding "
                               f"on the date of issue.", base))
    story.append(Spacer(1, 12))
    if tc.get("promoted_to"):
        story += [Paragraph(f"{p['He']} has been promoted from class <b>{e(tc.get('promoted_from') or tc.get('leaving_grade'))}</b> to "
                            f"<b>{e(tc.get('promoted_to'))}</b>.", base), Spacer(1, 12)]
    story += [Paragraph("(The following information must be supplied only if the student leaves at the end of the academic year).", base),
              Spacer(1, 12),
              Paragraph(f"Remarks: &nbsp;{bu(str(tc['student_name']).upper() + ' ' + (tc.get('remarks') or ''))}", base), Spacer(1, 16),
              Paragraph(f"Attendance: &nbsp;{bu(tc.get('attendance'))}", base), Spacer(1, 8),
              Paragraph(f"Prepared by: &nbsp;{bu(tc.get('prepared_by') + '.')}", base), Spacer(1, 8),
              Paragraph(f"Date of Issue: {e(_d(tc.get('issue_date')))}.", base), Spacer(1, 70)]
    foot = Table([[Paragraph("School Stamp", base), Paragraph("School Head", ParagraphStyle("r2", parent=base, alignment=2))]], colWidths=["50%", "50%"])
    foot.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story.append(foot)

    def stamp(canvas, _doc):
        if duplicate_no and tc.get("status") != "cancelled":
            canvas.saveState()
            canvas.setFont("Helvetica-Bold", 10)
            canvas.setFillColor(colors.Color(0.75, 0.1, 0.1))
            canvas.drawCentredString(A4[0] / 2, A4[1] - 1.5 * cm, f"DUPLICATE COPY No. {duplicate_no}")
            canvas.setFont("Helvetica-Bold", 60)
            canvas.setFillColor(colors.Color(0.5, 0.5, 0.5, alpha=0.18))
            canvas.translate(A4[0] / 2, A4[1] / 2)
            canvas.rotate(35)
            canvas.drawCentredString(0, 0, "DUPLICATE")
            canvas.restoreState()
        if tc.get("status") == "cancelled":
            canvas.saveState()
            canvas.setFont("Helvetica-Bold", 64)
            canvas.setFillColor(colors.Color(0.85, 0.1, 0.1, alpha=0.25))
            canvas.translate(A4[0] / 2, A4[1] / 2)
            canvas.rotate(35)
            canvas.drawCentredString(0, 0, "CANCELLED")
            canvas.restoreState()

    doc.build(story, onFirstPage=stamp, onLaterPages=stamp)
    buf.seek(0)
    return buf


@router.get("/tc/{tc_id}/pdf")
async def tc_pdf(tc_id: str, request: Request, duplicate: bool = False):
    """The certificate as PDF. `duplicate=true` prints a marked duplicate copy of an issued certificate; every duplicate is
    numbered and logged (who, when) so extra copies can always be accounted for."""
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    tc = await db.tc_certificates.find_one({"tc_id": tc_id}, {"_id": 0})
    if not tc:
        raise HTTPException(status_code=404, detail="Transfer Certificate not found")
    dup_no = 0
    if duplicate:
        if tc.get("status") != "issued":
            raise HTTPException(status_code=400, detail="A duplicate can only be printed for an issued (not cancelled) certificate.")
        upd = await db.tc_certificates.find_one_and_update(
            {"tc_id": tc_id}, {"$inc": {"duplicate_count": 1},
                               "$push": {"duplicates": {"no": (tc.get("duplicate_count") or 0) + 1, "at": datetime.now(timezone.utc).isoformat(),
                                                        "by": user.get("name") or user.get("email")}}},
            return_document=True)
        dup_no = upd.get("duplicate_count", 1)
        await create_audit_log("transfer_certificate", tc_id, "duplicate_print", {"tc_number": tc["tc_number"], "duplicate_no": dup_no}, user)
    name = tc["tc_number"].replace("/", "-") + (f"-duplicate-{dup_no}" if dup_no else "")
    return StreamingResponse(build_tc_pdf(tc, dup_no), media_type="application/pdf",
                             headers={"Content-Disposition": f'inline; filename="{name}.pdf"'})
