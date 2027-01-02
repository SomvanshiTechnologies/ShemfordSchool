"""
Shemford Futuristic School — Admission / Onboarding Flow

Status flow:
  draft → class_selected → docs_uploaded → fee_collected → completed
                                           ↑
                         (docs_verified is tracked separately)

Steps:
  1. POST /onboarding/start          — collect student + parent info
  2. PUT  /onboarding/{id}/class     — select class, section, stream; get fee preview
  3. POST /onboarding/{id}/documents — upload mandatory documents
  4. PUT  /onboarding/{id}/documents/{doc_id}/verify  — admin verifies a document
  5. POST /onboarding/{id}/complete  — finalize: generate admission number,
                                       create student record, create ledger entries,
                                       create parent account
"""
from fastapi import APIRouter, HTTPException, Request
from typing import Optional
from datetime import datetime, timezone
import secrets
import re as _re

from database import db
from models import (
    UserRole, UserBase, StudentBase, OnboardingApplication, StudentDocument,
    REQUIRED_DOCUMENTS, CLASSES_WITH_STREAMS
)
from auth_utils import hash_password, student_default_password, require_roles, generate_admission_number, create_audit_log, request_session, can_give_discount
from routes.fees import admission_month_options, clean_selected_months, admission_month_of, apply_head_discounts, _parse_head_discounts, _require_active_category, get_fee_config, create_admission_ledger, build_admission_fee_breakdown, current_academic_year, active_session, ensure_session_writable
from routes.students import get_next_roll_number

router = APIRouter()


def needs_stream(class_name: str) -> bool:
    return any(c in class_name for c in CLASSES_WITH_STREAMS)


# ─────────────────────────────────────────────────────────────────────────────
# Step 1: Start application
# ─────────────────────────────────────────────────────────────────────────────

async def _resolve_sibling(user: dict, is_sibling, sibling_student_id, parent_email):
    """The sibling choice of an admission -> (is_sibling, sibling_student_id). Rules: an accountant needs the discount switch; a
    given sibling (internal id or admission number, this session's or an earlier one's, active or not) must exist; with none given
    a sibling is looked for by parent e-mail, and the discount is honoured even when no record can be linked."""
    is_sibling = bool(is_sibling)
    sibling_student_id = str(sibling_student_id).strip() if sibling_student_id else None
    if user["role"] == UserRole.ACCOUNTANT and not can_give_discount(user) and (is_sibling or sibling_student_id):
        raise HTTPException(status_code=403, detail="Giving discounts is switched off for your account. Ask an admin to enable it.")
    if not is_sibling:
        return False, None
    if sibling_student_id:
        sibling = await db.students.find_one(
            {"$or": [{"student_id": sibling_student_id}, {"admission_number": sibling_student_id}]}, {"_id": 0})
        if not sibling:
            raise HTTPException(status_code=400, detail="Sibling student not found. Search by name or admission number and pick the student from the list.")
        return True, sibling["student_id"]
    if parent_email:
        sibling = (await db.students.find_one({"parent_email": parent_email, "is_active": True}, {"_id": 0})
                   or await db.students.find_one({"parent_email": parent_email}, {"_id": 0}))
        if sibling:
            return True, sibling["student_id"]
    return True, None


@router.post("/onboarding/start")
async def start_onboarding(request: Request):
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    
    try:
        body = await request.json()
    except Exception as e:
        raise HTTPException(
            status_code=400,
            detail="Invalid request format. Please check the submitted data."
        )

    # The sibling flag triggers an automatic sibling discount: admin, or an accountant with the discount switch on.
    if user["role"] == UserRole.ACCOUNTANT and not can_give_discount(user) and (body.get("is_sibling") or body.get("sibling_student_id")):
        raise HTTPException(status_code=403, detail="Giving discounts is switched off for your account. Ask an admin to enable it.")

    # Normalize optional email fields: an empty string fails EmailStr validation
    # (which would surface as an uncaught 500), so treat "" / whitespace as None.
    for _ef in ("email", "parent_email", "mother_email"):
        if not (str(body.get(_ef) or "")).strip():
            body[_ef] = None

    # ── Required field validation ───────────────────────────────────────────
    # Only the fields marked mandatory (*) in the admission form are required.
    # Parent / mother details are optional — the admin can fill them in later.
    REQUIRED_FIELDS = {
        "first_name": "First Name",
        "last_name": "Last Name",
        "gender": "Gender",
        "date_of_birth": "Date of Birth",
        "phone": "Phone",
        "address": "Address",
    }
    validation_errors = {}
    for field, label in REQUIRED_FIELDS.items():
        val = body.get(field)
        if not val or (isinstance(val, str) and not val.strip()):
            validation_errors[field] = f"{label} is required"

    # Phone numbers must be exactly 10 digits. Normalize accepted values to
    # digits-only so the DB always stores a clean 10-digit number.
    import re as _re
    for _pf, _plabel in (("phone", "Phone"),
                         ("parent_phone", "Contact number"),
                         ("mother_phone", "Mother contact")):
        _val = (str(body.get(_pf) or "")).strip()
        if not _val:
            continue  # required-ness (student phone) handled by REQUIRED_FIELDS above
        _digits = _re.sub(r"\D", "", _val)
        if len(_digits) != 10:
            validation_errors[_pf] = f"{_plabel} must be exactly 10 digits"
        else:
            body[_pf] = _digits

    if validation_errors:
        error_messages = " | ".join([f"{k}: {v}" for k, v in validation_errors.items()])
        raise HTTPException(
            status_code=400,
            detail=f"Missing required fields: {error_messages}"
        )

    # Duplicate check in existing students and onboarding applications
    # Run both queries in parallel for better performance
    resume_app = None
    if body.get("date_of_birth"):
        import asyncio
        existing_student, existing_onb = await asyncio.gather(
            db.students.find_one({
                "first_name": body.get("first_name", ""),
                "last_name": body.get("last_name", ""),
                "date_of_birth": body["date_of_birth"],
                "is_active": True
            }, {"_id": 0}),
            db.onboarding.find_one({
                "first_name": body.get("first_name", ""),
                "last_name": body.get("last_name", ""),
                "date_of_birth": body["date_of_birth"],
                "status": {"$nin": ["rejected", "completed"]}
            }, {"_id": 0})
        )
        if existing_student:
            raise HTTPException(
                status_code=400,
                detail=f"Duplicate student: {existing_student['first_name']} {existing_student['last_name']} "
                       f"(Admission: {existing_student['admission_number']})"
            )
        if existing_onb:
            # The admin who started this admission may pick it up again (e.g. the window was closed or the page
            # refreshed): the saved draft is resumed (after the details below are validated) instead of creating a
            # second record. Anyone else is still refused.
            if existing_onb.get("created_by") == user["user_id"]:
                resume_app = existing_onb
            else:
                raise HTTPException(
                    status_code=400,
                    detail="An active onboarding application already exists for this student (started by another user)"
                )

    # Sibling check (the discount is honoured even when no record can be linked)
    is_sibling, sibling_student_id = await _resolve_sibling(user, body.get("is_sibling", False), body.get("sibling_student_id"), body.get("parent_email"))

    app_obj = OnboardingApplication(
        **{k: v for k, v in body.items() if k not in ("is_sibling", "sibling_student_id")},
        is_sibling=is_sibling,
        sibling_student_id=sibling_student_id,
        created_by=user["user_id"]
    )
    app_dict = app_obj.model_dump()
    app_dict["created_at"] = app_dict["created_at"].isoformat()

    if resume_app:
        # Resuming your own draft: whatever was typed this time is the latest information, so it is saved into the
        # existing draft (whether or not the class was already chosen). No second record is created, and the name /
        # date of birth that identify the student are unchanged (they matched).
        editable = ("gender", "phone", "address", "email", "parent_name", "parent_phone", "parent_email",
                    "mother_name", "mother_phone", "mother_email")
        changes = {k: app_dict[k] for k in editable if k in body}
        if "is_sibling" in body:
            changes["is_sibling"] = is_sibling
            changes["sibling_student_id"] = sibling_student_id
        changes["details_updated_at"] = datetime.now(timezone.utc).isoformat()
        await db.onboarding.update_one({"onboarding_id": resume_app["onboarding_id"]}, {"$set": changes})
        await create_audit_log("onboarding", resume_app["onboarding_id"], "resume",
                               {"fields": sorted(k for k in changes if k != "details_updated_at")}, user)
        fresh = await db.onboarding.find_one({"onboarding_id": resume_app["onboarding_id"]}, {"_id": 0})
        fresh["resumed"] = True
        return fresh

    await db.onboarding.insert_one(app_dict)
    app_dict.pop("_id", None)

    await create_audit_log("onboarding", app_obj.onboarding_id, "create", {}, user)
    return app_dict


@router.post("/onboarding/{onboarding_id}/cancel")
async def cancel_onboarding(onboarding_id: str, request: Request):
    """Throw away an admission that has not been completed (the "Discard admission" choice). Only the user who started
    it, or an admin, can do this. The record is kept and marked rejected - nothing is deleted - which frees the
    student to be admitted again."""
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    app = await db.onboarding.find_one({"onboarding_id": onboarding_id}, {"_id": 0})
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    if app.get("status") == "completed":
        raise HTTPException(status_code=400, detail="This admission is already completed and cannot be discarded.")
    if app.get("status") == "rejected":
        return {"message": "Already discarded"}
    if user["role"] != UserRole.ADMIN and app.get("created_by") != user["user_id"]:
        raise HTTPException(status_code=403, detail="Only the user who started this admission (or an admin) can discard it.")
    if app.get("admission_fee_paid") or app.get("admission_fee_payment_id") or app.get("admission_fee_receipt"):
        raise HTTPException(status_code=409, detail="The admission fee has already been paid"
                            f"{' (receipt ' + app['admission_fee_receipt'] + ')' if app.get('admission_fee_receipt') else ''}"
                            ", so this admission cannot be discarded. Complete it instead.")
    await db.onboarding.update_one({"onboarding_id": onboarding_id}, {"$set": {
        "status": "rejected", "rejection_reason": "Discarded by user",
        "rejected_at": datetime.now(timezone.utc).isoformat(), "rejected_by": user["user_id"]}})
    await create_audit_log("onboarding", onboarding_id, "discard", {}, user)
    return {"message": "Admission discarded"}


# ─────────────────────────────────────────────────────────────────────────────
# Step 2: Select class, section, stream
# ─────────────────────────────────────────────────────────────────────────────

@router.put("/onboarding/{onboarding_id}/class")
async def set_onboarding_class(onboarding_id: str, request: Request):
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    body = await request.json()

    app = await db.onboarding.find_one({"onboarding_id": onboarding_id}, {"_id": 0})
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    if app["status"] == "completed":
        raise HTTPException(status_code=400, detail="Cannot change class — admission is already completed.")

    class_name = body.get("class_name")
    section = body.get("section")
    stream = body.get("stream")  # required for class 11/12
    # Admission belongs to the session the admin is operating in.
    academic_year = body.get("academic_year") or request_session(request) or await active_session()

    if not class_name or not section:
        raise HTTPException(status_code=400, detail="class_name and section are required")

    cls = await db.class_structures.find_one({"name": class_name, "is_active": True}, {"_id": 0})
    if not cls:
        raise HTTPException(status_code=400, detail=f"Class '{class_name}' not found")

    # Stream validation
    if needs_stream(class_name):
        if not stream:
            raise HTTPException(
                status_code=400,
                detail="Stream (science or humanities) is required for Class 11th and 12th"
            )
        allowed_streams = cls.get("streams", ["science", "humanities"])
        if stream not in allowed_streams:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid stream '{stream}'. Allowed: {allowed_streams}"
            )
    else:
        if stream:
            raise HTTPException(
                status_code=400,
                detail=f"Stream cannot be assigned to {class_name}. Only Class 11th and 12th have streams."
            )

    # Section capacity check (stream-aware for 11th/12th)
    section_info = next((s for s in cls.get("sections", []) if s["section_name"] == section), None)
    if not section_info:
        raise HTTPException(status_code=400, detail=f"Section '{section}' not found in {class_name}")

    count_query = {"class_name": class_name, "section": section, "is_active": True}
    if stream:
        count_query["stream"] = stream
    current_count = await db.students.count_documents(count_query)
    capacity = section_info.get("capacity", 40)
    if current_count >= capacity:
        raise HTTPException(
            status_code=400,
            detail=f"Section {section} is full ({current_count}/{capacity} seats taken)"
        )

    # Fetch fee component config
    cfg = await get_fee_config(class_name, academic_year, stream)
    if not cfg:
        raise HTTPException(
            status_code=400,
            detail=f"No fee configuration found for {class_name}"
                   + (f" ({stream})" if stream else "")
                   + f" for {academic_year}. "
                   + "Please contact admin to configure fees. "
                   + "Admin can run POST /fees/components/ensure-defaults to auto-create default fees."
        )

    # The sibling tick is on this step of the screen as well, so it is taken from here too (it used to be read only from the
    # first step, which made a tick on this step do nothing).
    is_sibling = app.get("is_sibling", False)
    sibling_update = {}
    if "is_sibling" in body:
        is_sibling, sib_id = await _resolve_sibling(user, body.get("is_sibling"), body.get("sibling_student_id"), app.get("parent_email"))
        sibling_update = {"is_sibling": is_sibling, "sibling_student_id": sib_id}
    fee_breakdown = build_admission_fee_breakdown(cfg, is_sibling)

    admission_time_fee = round(sum(item["net_amount"] for item in fee_breakdown), 2)
    # Total annual = yearly fees + 12 months tuition
    total_annual = (
        sum(item["net_amount"] for item in fee_breakdown if item["fee_type"] in ["one_time", "yearly"])
        + (cfg.get("monthly_tuition", 0) + cfg.get("e_learning_fee", 0)) * 12
    )

    update = {
        "class_name": class_name,
        "section": section,
        "stream": stream,
        "academic_year": academic_year,
        "status": "class_selected",
        "fee_breakdown": fee_breakdown,
        "admission_time_fee": admission_time_fee,
        "total_annual_fee": round(total_annual, 2),
        "seats_available": capacity - current_count,
        **sibling_update,
    }
    await db.onboarding.update_one({"onboarding_id": onboarding_id}, {"$set": update})

    updated = await db.onboarding.find_one({"onboarding_id": onboarding_id}, {"_id": 0})
    return updated


# ─────────────────────────────────────────────────────────────────────────────
# Step 3: Document upload
# ─────────────────────────────────────────────────────────────────────────────

async def _bump_admission_counter(session: str, number: str):
    """A hand-typed number from the session's own series (e.g. 260150) moves the automatic counter past it, so the
    next automatic number can never collide with it."""
    m = _re.match(r"^(\d{4})-\d{4}$", session or "")
    if not m:
        return
    year = int(m.group(1))
    mm = _re.fullmatch(rf"{year % 100:02d}(\d{{4}})", number)
    if mm:
        await db.counters.update_one({"_id": f"admission_{year}"},
                                     [{"$set": {"seq": {"$max": [{"$ifNull": ["$seq", 0]}, int(mm.group(1)), 100]}}}], upsert=True)


def _valid_admission_date(value) -> str:
    """The admission date: today unless a PAST date was chosen (a back-dated admission). Never a future date."""
    v = str(value or "").strip()[:10]
    if not v:
        return datetime.now().strftime("%Y-%m-%d")
    try:
        d = datetime.strptime(v, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Enter a valid admission date.")
    if d > datetime.now().date():
        raise HTTPException(status_code=400, detail="The admission date cannot be in the future.")
    return v


@router.get("/onboarding/{onboarding_id}/fee-preview")
async def admission_fee_preview(onboarding_id: str, request: Request, months: Optional[str] = None, admission_date: Optional[str] = None):
    """The admission fee breakdown for the monthly fees the admin has ticked (comma-separated YYYY-MM; none = the first
    month), plus the months that can be ticked. Used by the fee step of the admission form."""
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    app = await db.onboarding.find_one({"onboarding_id": onboarding_id}, {"_id": 0})
    if not app or not app.get("class_name"):
        raise HTTPException(status_code=404, detail="Select the class first.")
    academic_year = app.get("academic_year") or request_session(request) or await active_session()
    cfg = await get_fee_config(app["class_name"], academic_year, app.get("stream"))
    if not cfg:
        raise HTTPException(status_code=400, detail="No fee configuration found for this class.")
    today = _valid_admission_date(admission_date)
    options = admission_month_options(academic_year, today)
    chosen = clean_selected_months(academic_year, months, today) if months is not None else None
    breakdown = build_admission_fee_breakdown(cfg, app.get("is_sibling", False), chosen)
    admission_time_fee = round(sum(i["net_amount"] for i in breakdown), 2)
    total_annual = (sum(i["net_amount"] for i in breakdown if i["fee_type"] in ["one_time", "yearly"])
                    + (cfg.get("monthly_tuition", 0) + cfg.get("e_learning_fee", 0)) * 12)
    # what ONE month costs, so the form can show every month's amount whether it is ticked or not
    tuition, e_learning = float(cfg.get("monthly_tuition", 0) or 0), float(cfg.get("e_learning_fee", 0) or 0)
    sib = float(cfg.get("sibling_tuition_discount_amount", 0) or 0) if app.get("is_sibling") else 0.0
    sib = min(sib, tuition)
    per_month = {"tuition": tuition, "e_learning": e_learning, "tuition_discount": sib, "net": round(tuition - sib + e_learning, 2)}
    return {"fee_breakdown": breakdown, "admission_time_fee": admission_time_fee, "total_annual_fee": round(total_annual, 2),
            "month_options": options["months"], "selected_months": chosen if chosen is not None else options["default"],
            "per_month": per_month}


@router.get("/onboarding/next-admission-number")
async def next_admission_number(request: Request):
    """The number the next admission in the selected session would get (shown on the admission form; not reserved)."""
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    session = request_session(request) or await active_session()
    m = _re.match(r"^(\d{4})-\d{4}$", session or "")
    year = int(m.group(1)) if m else datetime.now().year
    from auth_utils import ADMISSION_SERIAL_START
    c = await db.counters.find_one({"_id": f"admission_{year}"}, {"_id": 0, "seq": 1})
    seq = max((c or {}).get("seq", 0), ADMISSION_SERIAL_START - 1) + 1
    number = f"{year % 100:02d}{seq:04d}"
    while await db.students.find_one({"admission_number": number}, {"_id": 1}):
        seq += 1
        number = f"{year % 100:02d}{seq:04d}"
    return {"admission_number": number, "session": session}


@router.get("/onboarding/{onboarding_id}/documents/required")
async def get_required_documents(onboarding_id: str, request: Request):
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    app = await db.onboarding.find_one({"onboarding_id": onboarding_id}, {"_id": 0})
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")

    # Fetch already uploaded docs
    uploaded = await db.student_documents.find(
        {"onboarding_id": onboarding_id}, {"_id": 0}
    ).to_list(50)
    uploaded_types = {d["document_type"]: d for d in uploaded}

    result = []
    for req in REQUIRED_DOCUMENTS:
        uploaded_doc = uploaded_types.get(req["type"])
        result.append({
            **req,
            "uploaded": uploaded_doc is not None,
            "document": uploaded_doc,
        })
    return result


@router.post("/onboarding/{onboarding_id}/documents")
async def upload_document(onboarding_id: str, request: Request):
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    body = await request.json()

    app = await db.onboarding.find_one({"onboarding_id": onboarding_id}, {"_id": 0})
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    if app["status"] == "completed":
        raise HTTPException(status_code=400, detail="Application already completed")

    document_type = body.get("document_type")
    if not document_type:
        raise HTTPException(status_code=400, detail="document_type is required")

    # Replace existing document of same type
    await db.student_documents.delete_many({
        "onboarding_id": onboarding_id, "document_type": document_type
    })

    req_doc = next((d for d in REQUIRED_DOCUMENTS if d["type"] == document_type), None)
    is_mandatory = req_doc["mandatory"] if req_doc else False

    doc = StudentDocument(
        onboarding_id=onboarding_id,
        document_type=document_type,
        document_name=body.get("document_name", document_type.replace("_", " ").title()),
        file_url=body.get("file_url"),
        file_name=body.get("file_name"),
        is_mandatory=is_mandatory,
        status="uploaded",
        uploaded_by=user["user_id"],
    )
    d = doc.model_dump()
    d["created_at"] = d["created_at"].isoformat()
    await db.student_documents.insert_one(d)
    d.pop("_id", None)

    # Check if all mandatory docs are uploaded
    uploaded_mandatory = await db.student_documents.count_documents({
        "onboarding_id": onboarding_id,
        "is_mandatory": True,
        "status": {"$in": ["uploaded", "verified"]}
    })
    required_mandatory = sum(1 for rd in REQUIRED_DOCUMENTS if rd["mandatory"])
    all_uploaded = uploaded_mandatory >= required_mandatory

    if all_uploaded and app["status"] == "class_selected":
        await db.onboarding.update_one(
            {"onboarding_id": onboarding_id},
            {"$set": {"status": "docs_uploaded", "documents_uploaded": True}}
        )

    return {"document": d, "all_mandatory_uploaded": all_uploaded}


@router.put("/onboarding/{onboarding_id}/documents/{document_id}/verify")
async def verify_document(onboarding_id: str, document_id: str, request: Request):
    user = await require_roles(UserRole.ADMIN)(request)
    body = await request.json()
    action = body.get("action", "verify")  # "verify" or "reject"

    doc = await db.student_documents.find_one({
        "document_id": document_id, "onboarding_id": onboarding_id
    }, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    update = {
        "verified_by": user["user_id"],
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }
    if action == "verify":
        update["status"] = "verified"
    elif action == "reject":
        update["status"] = "rejected"
        update["rejection_reason"] = body.get("rejection_reason", "Document rejected by admin")
    else:
        raise HTTPException(status_code=400, detail="action must be 'verify' or 'reject'")

    await db.student_documents.update_one({"document_id": document_id}, {"$set": update})

    # Update application documents_verified flag if all mandatory docs are verified
    verified_mandatory = await db.student_documents.count_documents({
        "onboarding_id": onboarding_id, "is_mandatory": True, "status": "verified"
    })
    required_mandatory = sum(1 for rd in REQUIRED_DOCUMENTS if rd["mandatory"])
    if verified_mandatory >= required_mandatory:
        await db.onboarding.update_one(
            {"onboarding_id": onboarding_id},
            {"$set": {"documents_verified": True}}
        )

    return {"message": f"Document {action}ed", "document_id": document_id}


# ─────────────────────────────────────────────────────────────────────────────
# Step 4+5: Complete admission
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/onboarding/{onboarding_id}/complete")
async def complete_onboarding(onboarding_id: str, request: Request):
    """
    Finalize the admission:
    - Validates documents are uploaded (verified if not overridden)
    - Creates student record
    - Creates parent user account
    - Creates full fee ledger (one-time + yearly + all 12 monthly tuition)
    - Marks status = completed
    """
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    body = await request.json()
    admin_override = body.get("admin_override", False)

    # Optional discount given at admission ({"category_id", "amount" (rupees), "reason"}). Admin or accountant, like the Apply
    # Discount form, and checked BEFORE anything is created so a bad value never leaves a half-admitted student.
    discount = body.get("discount") or None
    discount_category = None
    # "items": [{"fee_component", "amount"}] gives a discount per fee head; a plain "amount" means the monthly fee.
    discount_heads = {}
    if discount:
        discount_heads = _parse_head_discounts(discount.get("items"), discount.get("amount")) if (discount.get("items") or float(discount.get("amount") or 0) > 0) else {}
    if discount and discount_heads:
        if not can_give_discount(user):
            raise HTTPException(status_code=403, detail="Giving discounts is switched off for your account. Ask an admin to enable it.")
        discount["amount"] = round(sum(discount_heads.values()), 2)
        discount_category = await _require_active_category(discount.get("category_id"))
    else:
        discount = None

    app = await db.onboarding.find_one({"onboarding_id": onboarding_id}, {"_id": 0})
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    if app["status"] == "completed":
        raise HTTPException(status_code=400, detail="Application already completed")
    if app["status"] not in ["class_selected", "docs_uploaded", "fee_collected"] and not admin_override:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot complete at status '{app['status']}'. Please select class first."
        )

    # Document check
    if not admin_override:
        missing_mandatory = []
        for req_doc in REQUIRED_DOCUMENTS:
            if req_doc["mandatory"]:
                uploaded = await db.student_documents.find_one({
                    "onboarding_id": onboarding_id,
                    "document_type": req_doc["type"],
                    "status": {"$in": ["uploaded", "verified"]}
                }, {"_id": 0})
                if not uploaded:
                    missing_mandatory.append(req_doc["name"])
        if missing_mandatory:
            raise HTTPException(
                status_code=400,
                detail=f"Missing mandatory documents: {', '.join(missing_mandatory)}. "
                       "Upload all required documents or use admin_override."
            )

    # Section capacity re-check
    cls = await db.class_structures.find_one({"name": app["class_name"], "is_active": True}, {"_id": 0})
    if cls:
        for s in cls.get("sections", []):
            if s["section_name"] == app["section"]:
                current = await db.students.count_documents(
                    {"class_name": app["class_name"], "section": app["section"], "is_active": True}
                )
                if current >= s.get("capacity", 40) and not admin_override:
                    raise HTTPException(status_code=400, detail="Section is full. Use admin_override if needed.")

    # Admission number: the next automatic one, unless an admin typed their own
    academic_year = app.get("academic_year") or request_session(request) or await active_session()
    manual_no = str(body.get("admission_number") or "").strip()
    if manual_no:
        if not _re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9/\-_.]{1,29}", manual_no):
            raise HTTPException(status_code=400, detail="Admission number can use letters, digits and / - _ . only (2-30 characters).")
        if await db.students.find_one({"admission_number": {"$regex": f"^{_re.escape(manual_no)}$", "$options": "i"}}, {"_id": 1}):
            raise HTTPException(status_code=409, detail=f"Admission number {manual_no} already belongs to another student.")
        admission_number = manual_no
        await _bump_admission_counter(academic_year, manual_no)
    else:
        admission_number = await generate_admission_number(academic_year)
    # Past (archived) years are read-only — can't admit into a closed session.
    await ensure_session_writable(academic_year)

    # Auto-assign roll number (academic year + class-section-stream scoped, sequential from 1)
    roll_number = str(await get_next_roll_number(
        app["class_name"], app["section"], app.get("stream"), academic_year
    ))

    # Create student record
    student_obj = StudentBase(
        first_name=app["first_name"],
        last_name=app["last_name"],
        email=(app.get("email") or None),
        phone=app.get("mother_phone") or app.get("phone"),     # student phone = mother's number
        date_of_birth=app.get("date_of_birth"),
        gender=app.get("gender", "male"),
        address=app.get("address"),
        class_name=app["class_name"],
        section=app["section"],
        stream=app.get("stream"),
        parent_name=app.get("parent_name"),
        parent_phone=app.get("parent_phone"),
        parent_email=(app.get("parent_email") or None),
        mother_name=app.get("mother_name"),
        mother_phone=app.get("mother_phone"),
        mother_email=(app.get("mother_email") or None),
        admission_number=admission_number,
        admission_date=_valid_admission_date(body.get("admission_date")),
        academic_year=academic_year,
        roll_number=roll_number,
        is_sibling=app.get("is_sibling", False),
        sibling_student_id=app.get("sibling_student_id"),
        fee_status="pending",
    )
    student_dict = student_obj.model_dump()
    student_dict["created_at"] = student_dict["created_at"].isoformat()
    student_dict["onboarding_id"] = onboarding_id
    await db.students.insert_one(student_dict)
    student_dict.pop("_id", None)

    # Create fee ledger entries
    cfg = await get_fee_config(app["class_name"], academic_year, app.get("stream"))
    ledger_count = 0
    if cfg:
        admission_month = student_obj.admission_date[:7]
        picked = clean_selected_months(academic_year, body.get("fees_months"), student_obj.admission_date)
        ledger_count = await create_admission_ledger(
            student_dict, cfg, academic_year, admission_month, from_month=(min(picked) if picked else None)
        )
    discount_entries = 0
    if discount:
        discount_entries = await apply_head_discounts(
            student_obj.student_id, discount_heads,
            (discount.get("reason") or "").strip() or "Admission discount", discount_category, user, strict=False)

    # Create / link parent user account
    parent_account = None
    if app.get("parent_email"):
        existing_parent = await db.users.find_one({"email": app["parent_email"]}, {"_id": 0})
        if not existing_parent:
            temp_password = secrets.token_urlsafe(8)
            parent_obj = UserBase(
                email=app["parent_email"],
                name=app.get("parent_name", f"Parent of {app['first_name']}"),
                role=UserRole.PARENT,
                phone=app.get("parent_phone"),
            )
            p_dict = parent_obj.model_dump()
            p_dict["password_hash"] = hash_password(temp_password)
            p_dict["created_at"] = p_dict["created_at"].isoformat()
            await db.users.insert_one(p_dict)
            await db.students.update_one(
                {"student_id": student_obj.student_id},
                {"$set": {
                    "parent_id": parent_obj.user_id,
                }}
            )
            parent_account = {
                "email": app["parent_email"],
                "temp_password": temp_password,
                "user_id": parent_obj.user_id,
            }
        else:
            await db.students.update_one(
                {"student_id": student_obj.student_id},
                {"$set": {"parent_id": existing_parent["user_id"]}}
            )

    # Create the student login account. Students sign in with their ADMISSION
    # NUMBER, so EVERY student needs an account — even when no real email was
    # given we provision one against a synthetic address (their student_id is
    # alphanumeric, so it's a valid email local-part). Without this, an
    # email-less student has no users record and admission-number login fails
    # with "Invalid credentials".
    student_account = None
    real_email = (app.get("email") or "").strip().lower()
    # A login email must be unique to one account. If the entered email is
    # already taken (e.g. another student/parent uses it), fall back to a
    # synthetic per-student address so this student gets their OWN login and is
    # never merged into someone else's account (which would bleed attendance/
    # marks/fees between two students).
    if real_email and await db.users.find_one({"email": real_email}, {"_id": 0, "user_id": 1}):
        real_email = ""
    student_email = real_email or f"{student_obj.student_id.lower()}@student.shemford.in"
    existing_student_user = await db.users.find_one({"email": student_email}, {"_id": 0})
    if not existing_student_user:
        # Students log in with their admission number + DOB (DDMMYYYY).
        student_temp_password = (student_default_password(app.get("date_of_birth"))
                                 or secrets.token_urlsafe(8))
        student_user = UserBase(
            email=student_email,
            name=f"{app['first_name']} {app.get('last_name', '')}".strip(),
            role=UserRole.STUDENT,
            phone=app.get("mother_phone") or app.get("phone"),
        )
        su_dict = student_user.model_dump()
        su_dict["password_hash"] = hash_password(student_temp_password)
        su_dict["created_at"] = su_dict["created_at"].isoformat()
        await db.users.insert_one(su_dict)
        await db.students.update_one(
            {"student_id": student_obj.student_id},
            {"$set": {
                "user_id": student_user.user_id,
                # the generated login address stays inside the login account — the student adds their own email later
                **({"email": student_email} if real_email else {}),
            }}
        )
        student_account = {
            "email": student_email,
            "temp_password": student_temp_password,
            "user_id": student_user.user_id,
        }

    # Attach student_id to uploaded documents
    await db.student_documents.update_many(
        {"onboarding_id": onboarding_id},
        {"$set": {"student_id": student_obj.student_id}}
    )

    # Mark application completed
    await db.onboarding.update_one(
        {"onboarding_id": onboarding_id},
        {"$set": {
            "status": "completed",
            "student_id": student_obj.student_id,
            "admission_number": admission_number,
            "admin_override": admin_override,
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "admission_payment_status": "pending",      # until the admission payment is recorded (or fails)
            "admission_payment_error": None,
        }}
    )

    await create_audit_log("student", student_obj.student_id, "onboard", {
        "admission_number": admission_number,
        "class": app["class_name"],
        "section": app["section"],
        "stream": app.get("stream"),
        "academic_year": academic_year,
        "ledger_entries": ledger_count,
        **({"discount_amount": discount["amount"], "discount_category": discount_category["name"],
            "discount_entries": discount_entries} if discount else {}),
    }, user)

    return {
        "student": student_dict,
        "admission_number": admission_number,
        "student_id": student_obj.student_id,
        "academic_year": academic_year,
        "ledger_entries_created": ledger_count,
        "parent_account": parent_account,
        "student_account": student_account,
        "message": f"Student admitted successfully. Admission No: {admission_number}",
    }


# ─────────────────────────────────────────────────────────────────────────────
# List applications
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/onboarding")
async def list_onboarding_applications(request: Request, status: Optional[str] = None):
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    query = {}
    if status:
        query["status"] = status
    apps = await db.onboarding.find(query, {"_id": 0}).sort("created_at", -1).to_list(500)
    return apps


@router.get("/onboarding/{onboarding_id}")
async def get_onboarding_application(onboarding_id: str, request: Request):
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    app = await db.onboarding.find_one({"onboarding_id": onboarding_id}, {"_id": 0})
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    # Attach documents
    docs = await db.student_documents.find({"onboarding_id": onboarding_id}, {"_id": 0}).to_list(50)
    app["documents"] = docs
    return app


@router.get("/onboarding/draft/list")
async def list_draft_onboarding_applications(request: Request):
    """
    Get all draft onboarding applications (students not yet fully enrolled).
    These are student profiles that have been created but not completed onboarding.
    """
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    apps = await db.onboarding.find(
        {"status": "draft"},
        {"_id": 0}
    ).sort("created_at", -1).to_list(500)
    
    # Enrich with document count
    for app in apps:
        doc_count = await db.student_documents.count_documents({"onboarding_id": app["onboarding_id"]})
        app["document_count"] = doc_count
    
    return {
        "total": len(apps),
        "draft_applications": apps
    }
