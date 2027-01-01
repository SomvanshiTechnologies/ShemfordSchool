from fastapi import APIRouter, HTTPException, Request
import os
import logging

from database import db
from models import UserRole
from auth_utils import (
    get_current_user, require_roles, hash_password, verify_password,
    create_audit_log, revoke_all_refresh_tokens
)

router = APIRouter()
logger = logging.getLogger(__name__)

_DEFAULT_PROFILE = {
    "school_name": "Shemford Futuristic School",
    "address": "",
    "city": "",
    "state": "",
    "pincode": "",
    "phone": "",
    "email": "",
    "website": "",
    "affiliation_number": "",
    "principal_name": "",
}


@router.get("/settings/school")
async def get_school_profile(request: Request):
    await get_current_user(request)
    doc = await db.school_settings.find_one({"_id": "profile"}, {"_id": 0})
    return doc or _DEFAULT_PROFILE


@router.put("/settings/school")
async def update_school_profile(request: Request):
    admin = await require_roles(UserRole.ADMIN)(request)
    body = await request.json()

    allowed = {
        "school_name", "address", "city", "state", "pincode",
        "phone", "email", "website", "affiliation_number", "principal_name",
    }
    updates = {k: v for k, v in body.items() if k in allowed}
    if not updates:
        raise HTTPException(status_code=400, detail="No valid fields provided")

    await db.school_settings.update_one(
        {"_id": "profile"},
        {"$set": updates},
        upsert=True,
    )
    await create_audit_log("school_settings", "profile", "update", updates, admin)
    doc = await db.school_settings.find_one({"_id": "profile"}, {"_id": 0})
    return doc


def _computed_session() -> str:
    """Academic year by calendar: Apr–Mar. e.g. 2025-2026."""
    from datetime import datetime
    now = datetime.now()
    return f"{now.year}-{now.year + 1}" if now.month >= 4 else f"{now.year - 1}-{now.year}"


import re as _re
import uuid as _uuid
from datetime import datetime as _dt, timezone as _tz
_SESSION_RE = _re.compile(r"^\d{4}-\d{4}$")


def _validate_session_name(name: str) -> str:
    name = (name or "").strip()
    if not _SESSION_RE.match(name):
        raise HTTPException(status_code=400, detail="Session name must be YYYY-YYYY, e.g. 2025-2026")
    a, b = name.split("-")
    if int(b) != int(a) + 1:
        raise HTTPException(status_code=400, detail="Session years must be consecutive, e.g. 2025-2026")
    return name


def _status_vs_active(name: str, active: dict = None) -> str:
    """Status of a session that is not active, judged against the active one: a later year is Upcoming, an earlier year
    is Previous (archived). With no active session it falls back to the dates."""
    try:
        if active and active.get("session_name"):
            return "archived" if int(name.split("-")[0]) < int(active["session_name"].split("-")[0]) else "upcoming"
    except (ValueError, IndexError):
        pass
    return _derive_status(name, False)


def _derive_status(name: str, is_active: bool, explicit: str = None) -> str:
    """active if flagged; else explicit override, else by date window."""
    if is_active:
        return "active"
    if explicit in ("archived", "upcoming"):
        return explicit
    today = _dt.now().date().isoformat()
    try:
        start_year = int(name.split("-")[0])
        end = f"{start_year + 1}-03-31"
        return "archived" if end < today else "upcoming"
    except (ValueError, IndexError):
        return "archived"


async def _ensure_sessions_seeded():
    """
    Bootstrap the sessions collection (idempotent) from existing data so the
    new CRUD system has rows without a migration. Picks up every academic_year
    present in students/ledger + the previously-stored active session.
    """
    if await db.sessions.count_documents({}) > 0:
        return
    found = set()
    for coll in (db.students, db.student_ledger):
        for y in await coll.distinct("academic_year"):
            if y and _SESSION_RE.match(str(y)):
                found.add(str(y))
    legacy = await db.school_settings.find_one({"_id": "session"}, {"_id": 0})
    # Active session: the explicitly-stored value, else the latest year that has
    # real data, else (only for a truly empty DB) the calendar year. We do NOT
    # auto-create the calendar/future year as a session — sessions should come
    # from actual data or be created explicitly by the admin. Otherwise a fresh
    # deploy in (say) May would wrongly spawn next year's session and activate it.
    active = (legacy or {}).get("active_session")
    if not active:
        active = sorted(found)[-1] if found else _computed_session()
    found.add(active)

    now_iso = _dt.now(_tz.utc).isoformat()
    docs = []
    for name in sorted(found):
        sy = int(name.split("-")[0])
        is_active = (name == active)
        docs.append({
            "session_id": f"sess_{_uuid.uuid4().hex[:12]}",
            "session_name": name,
            "start_date": f"{sy}-04-01",
            "end_date": f"{sy + 1}-03-31",
            "status": _derive_status(name, is_active),
            "is_active": is_active,
            "created_at": now_iso,
            "updated_at": now_iso,
        })
    if docs:
        await db.sessions.insert_many(docs)
    await _auto_advance_session(initial=True)


async def _auto_advance_session(initial: bool = False):
    """
    First-time setup ONLY: when the sessions collection is being created for the first time, make the calendar's
    academic year the active session. After that the active session never changes by itself: there is no automatic
    April 1 switch. An admin changes it deliberately with "Activate" (POST /sessions/{id}/activate).
    """
    if not initial:
        return
    computed = _computed_session()
    active = await db.sessions.find_one({"is_active": True}, {"_id": 0, "session_name": 1, "session_id": 1})
    if active and active.get("session_name") == computed:
        return  # already on the right session, nothing to do

    now_iso = _dt.now(_tz.utc).isoformat()
    sy = int(computed.split("-")[0])

    existing = await db.sessions.find_one({"session_name": computed}, {"_id": 0, "session_id": 1})
    if not existing:
        session_id = f"sess_{_uuid.uuid4().hex[:12]}"
        await db.sessions.insert_one({
            "session_id": session_id,
            "session_name": computed,
            "start_date": f"{sy}-04-01",
            "end_date": f"{sy + 1}-03-31",
            "status": "active",
            "is_active": True,
            "created_at": now_iso,
            "updated_at": now_iso,
        })
    else:
        await db.sessions.update_one(
            {"session_name": computed},
            {"$set": {"is_active": True, "status": "active", "updated_at": now_iso}},
        )

    # Demote all other active sessions.
    async for cur in db.sessions.find(
        {"is_active": True, "session_name": {"$ne": computed}},
        {"_id": 0, "session_id": 1, "session_name": 1},
    ):
        await db.sessions.update_one(
            {"session_id": cur["session_id"]},
            {"$set": {
                "is_active": False,
                "status": _derive_status(cur["session_name"], False),
                "updated_at": now_iso,
            }},
        )

    # Keep legacy school_settings in sync.
    await db.school_settings.update_one(
        {"_id": "session"}, {"$set": {"active_session": computed}}, upsert=True
    )


async def _active_session_name() -> str:
    """The active session's name, with safe fallbacks."""
    await _auto_advance_session()
    doc = await db.sessions.find_one({"is_active": True}, {"_id": 0, "session_name": 1})
    if doc:
        return doc["session_name"]
    legacy = await db.school_settings.find_one({"_id": "session"}, {"_id": 0})
    return (legacy or {}).get("active_session") or _computed_session()


# ─── Sessions CRUD (Phase 1) ──────────────────────────────────────────────────

@router.get("/sessions")
async def list_sessions(request: Request):
    """All sessions, newest first. Any logged-in user may read."""
    await get_current_user(request)
    await _ensure_sessions_seeded()
    sessions = await db.sessions.find({}, {"_id": 0}).sort("session_name", -1).to_list(200)
    return sessions


@router.post("/sessions")
async def create_session(request: Request):
    """Admin: create a new academic session. It never ends or changes the current active session."""
    admin = await require_roles(UserRole.ADMIN)(request)
    await _ensure_sessions_seeded()
    body = await request.json()
    name = _validate_session_name(body.get("session_name"))
    if await db.sessions.find_one({"session_name": name}, {"_id": 0, "session_id": 1}):
        raise HTTPException(status_code=409, detail=f"Session {name} already exists")
    sy = int(name.split("-")[0])
    # A new session (including a future year) can be created while the current one is still running. It is added as
    # Upcoming (not active), so the current session keeps running until an admin explicitly activates the new one.

    # If records already carry this academic year (for example students upgraded into it before the session existed),
    # creating the session makes them visible. Tell the admin first and require an explicit confirmation.
    existing = {
        "students": await db.students.count_documents({"academic_year": name}),
        "payments": await db.fee_payments.count_documents({"academic_year": name}),
        "fee_entries": await db.student_ledger.count_documents({"academic_year": name}),
    }
    if any(existing.values()) and not body.get("confirm_existing_records"):
        import json as _json
        raise HTTPException(status_code=409, detail=_json.dumps({
            "code": "SESSION_HAS_RECORDS", "session_name": name, "counts": existing,
            "message": f"{name} already has {existing['students']} student record(s), {existing['payments']} payment(s) and "
                       f"{existing['fee_entries']} fee entries (for example from Upgradation). Creating the session will make them visible. "
                       "Nothing is copied, changed or deleted."}))
    cur_active = await db.sessions.find_one({"is_active": True}, {"_id": 0, "session_name": 1})
    now_iso = _dt.now(_tz.utc).isoformat()
    doc = {
        "session_id": f"sess_{_uuid.uuid4().hex[:12]}",
        "session_name": name,
        "start_date": body.get("start_date") or f"{sy}-04-01",
        "end_date": body.get("end_date") or f"{sy + 1}-03-31",
        "status": body.get("status") if body.get("status") in ("archived", "upcoming") else _status_vs_active(name, cur_active),
        "is_active": False,
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    await db.sessions.insert_one(doc)
    await create_audit_log("session", doc["session_id"], "create", {"session_name": name}, admin)
    doc.pop("_id", None)

    # Copy the fee structure from the chosen session (default: the active one). Never overwrites an existing configuration.
    active = await db.sessions.find_one({"is_active": True}, {"_id": 0, "session_name": 1})
    if "copy_fees_from" in body and not body.get("copy_fees_from"):
        doc["fee_structure_copy"] = None                 # the admin switched the copy off
    else:
        source = body.get("copy_fees_from") or (active or {}).get("session_name")
        doc["fee_structure_copy"] = await _copy_fee_structure(source, name, admin) if source and source != name else None
    return doc


async def _copy_fee_structure(source: str, target: str, admin: dict) -> dict:
    """Copy class-wise fee structures (including sibling discount amounts) from one session to another.

    Only classes that have no active configuration in the target are copied, so nothing existing is overwritten. The daily
    fine is institution-wide, so a copy takes the fine rate from the institution's current setting instead of carrying
    the source session's own value, which keeps one rule everywhere."""
    from routes.fees import _institution_fine
    inst = await _institution_fine()
    copied, skipped = 0, 0
    async for cfg in db.fee_component_configs.find({"academic_year": source, "is_active": True}, {"_id": 0}):
        clash = await db.fee_component_configs.find_one(
            {"academic_year": target, "class_name": cfg["class_name"], "stream": cfg.get("stream"), "is_active": True}, {"_id": 1})
        if clash:
            skipped += 1
            continue
        new = dict(cfg)
        new.update({
            "config_id": f"fcc_{_uuid.uuid4().hex[:10]}", "academic_year": target, "is_active": True,
            "created_at": _dt.now(_tz.utc).isoformat(), "updated_at": _dt.now(_tz.utc).isoformat(),
            "created_by": admin.get("user_id"), "copied_from_session": source, "copy_untouched": True,
            "late_fee": float((inst or {}).get("late_fee") or 0), "late_fee_enabled": bool(inst),
            "fine_go_live_date": (inst or {}).get("fine_go_live_date"),
        })
        await db.fee_component_configs.insert_one(new)
        copied += 1
    # The fine is institution-wide: every configuration in the target carries the same rate (the fee amounts of an
    # existing configuration are never touched; only its fine fields are kept in step with the institution's rule).
    await db.fee_component_configs.update_many(
        {"academic_year": target, "is_active": True},
        {"$set": {"late_fee": float((inst or {}).get("late_fee") or 0), "late_fee_enabled": bool(inst),
                  "fine_go_live_date": (inst or {}).get("fine_go_live_date")}})
    await create_audit_log("session", target, "copy_fee_structure", {"from": source, "to": target, "copied": copied, "skipped_existing": skipped}, admin)
    return {"from": source, "to": target, "copied": copied, "skipped_existing": skipped}


@router.post("/sessions/copy-fees")
async def copy_fees_between_sessions(request: Request):
    """Admin: copy the fee structure from one session into another (never overwrites existing configurations)."""
    admin = await require_roles(UserRole.ADMIN)(request)
    body = await request.json()
    src, dst = body.get("from_session"), body.get("to_session")
    names = {s["session_name"] async for s in db.sessions.find({}, {"_id": 0, "session_name": 1})}
    if src not in names or dst not in names or src == dst:
        raise HTTPException(status_code=400, detail="Choose two different existing sessions.")
    return await _copy_fee_structure(src, dst, admin)


@router.put("/sessions/{session_id}")
async def update_session(session_id: str, request: Request):
    """Admin: edit a session's dates / name / status."""
    admin = await require_roles(UserRole.ADMIN)(request)
    body = await request.json()
    sess = await db.sessions.find_one({"session_id": session_id}, {"_id": 0})
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    update = {}
    if "session_name" in body:
        name = _validate_session_name(body["session_name"])
        clash = await db.sessions.find_one(
            {"session_name": name, "session_id": {"$ne": session_id}}, {"_id": 0, "session_id": 1}
        )
        if clash:
            raise HTTPException(status_code=409, detail=f"Session {name} already exists")
        update["session_name"] = name
    if "start_date" in body:
        update["start_date"] = body["start_date"]
    if "end_date" in body:
        update["end_date"] = body["end_date"]
    if body.get("status") in ("archived", "upcoming") and not sess.get("is_active"):
        update["status"] = body["status"]
    if not update:
        raise HTTPException(status_code=400, detail="No valid fields to update")
    update["updated_at"] = _dt.now(_tz.utc).isoformat()
    await db.sessions.update_one({"session_id": session_id}, {"$set": update})
    await create_audit_log("session", session_id, "update", update, admin)
    return await db.sessions.find_one({"session_id": session_id}, {"_id": 0})


# Collections whose rows carry an academic year but are not "records" of the session: history/log/setup data.
_USAGE_SKIP = {"sessions", "fee_component_configs", "audit_logs", "counters", "jobs", "reset_attempts", "refresh_tokens",
               "jti_blocklist", "otp_challenges", "otp_send_log", "password_resets", "user_sessions", "daily_collection_reports"}
_USAGE_LABELS = {
    "students": "student records", "student_ledger": "fee entries", "fee_payments": "payments", "fee_installments": "fee instalments",
    "upgradation_records": "upgrade records", "student_session_history": "enrolment history rows", "onboarding": "admission applications",
    "class_structures": "class structures", "mark_records": "marks", "exam_definitions": "exams", "razorpay_orders": "online payment orders",
    "pos_orders": "card-machine orders", "attendance": "attendance records", "announcements": "announcements", "issues": "issues",
    "messages": "messages",
}


async def _session_usage(sess: dict) -> dict:
    """Everything in the database that belongs to this academic session. A session can be deleted only when this is empty.

    Records are found by their academic year (any collection that carries one) and, for collections that are tied to a
    session only by date (attendance, announcements, issues, messages), by falling inside the session's dates. Fee
    configurations are reported separately: an untouched copy made when the session was created is not a record."""
    name = sess["session_name"]
    start, end = sess.get("start_date") or "", sess.get("end_date") or ""
    linked: dict = {}
    for coll in await db.list_collection_names():
        if coll in _USAGE_SKIP or coll.startswith("system."):
            continue
        n = await db[coll].count_documents({"$or": [{"academic_year": name}, {"from_academic_year": name}, {"to_academic_year": name}]})
        if n:
            linked[coll] = n
    if start and end:
        for coll, field, lo, hi in (("attendance", "date", start, end), ("announcements", "created_at", start, end + "T99"),
                                    ("issues", "created_at", start, end + "T99"), ("messages", "created_at", start, end + "T99")):
            if coll in await db.list_collection_names():
                n = await db[coll].count_documents({field: {"$gte": lo, "$lte": hi}})
                if n:
                    linked[coll] = max(linked.get(coll, 0), n)
    cfgs = await db.fee_component_configs.find({"academic_year": name}, {"_id": 0, "copy_untouched": 1}).to_list(500)
    customised = sum(1 for c in cfgs if not c.get("copy_untouched"))
    return {
        "session_name": name,
        "records": {_USAGE_LABELS.get(k, k.replace("_", " ")): v for k, v in sorted(linked.items())},
        "fee_configurations": len(cfgs), "customised_fee_configurations": customised,
        "students_inactive": await db.students.count_documents({"academic_year": name, "is_active": False}),
        "students_active": await db.students.count_documents({"academic_year": name, "is_active": {"$ne": False}}),
        "has_records": bool(linked) or customised > 0,
    }


def _blocked_message(name: str, usage: dict) -> str:
    parts = [f"{v} {k}" for k, v in usage["records"].items()]
    if usage["customised_fee_configurations"]:
        parts.append(f"{usage['customised_fee_configurations']} fee configuration(s) that were set up for this session")
    note = ""
    if usage.get("students_inactive") and not usage.get("students_active"):
        note = (" The students in it are inactive, but deactivating a student keeps their records, payments and fee history "
                "with the session, so it still cannot be deleted.")
    return (f"Session {name} cannot be deleted because records are associated with it ({', '.join(parts)}).{note} "
            "A session that holds data is never deleted; nothing was changed.")


@router.get("/sessions/{session_id}/usage")
async def session_usage(session_id: str, request: Request):
    """Admin: what is linked to a session, and whether it can be deleted."""
    await require_roles(UserRole.ADMIN)(request)
    sess = await db.sessions.find_one({"session_id": session_id}, {"_id": 0})
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    usage = await _session_usage(sess)
    usage["deletable"] = (not sess.get("is_active")) and not usage["has_records"]
    usage["message"] = ("The active session cannot be deleted." if sess.get("is_active")
                        else _blocked_message(sess["session_name"], usage) if usage["has_records"] else "")
    return usage


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, request: Request):
    """Admin: delete an EMPTY session that is not active.

    Refused (never partially applied) when the session is active or when any student, admission, fee, payment, attendance
    or other academic record is linked to it. Only the session itself, and fee configurations that are untouched copies made
    when it was created, are removed; no other session or record is read for change."""
    admin = await require_roles(UserRole.ADMIN)(request)
    sess = await db.sessions.find_one({"session_id": session_id}, {"_id": 0})
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    name = sess["session_name"]
    if sess.get("is_active"):
        raise HTTPException(status_code=400, detail=f"{name} is the active session and cannot be deleted. Activate another session first.")
    usage = await _session_usage(sess)
    if usage["has_records"]:
        raise HTTPException(status_code=409, detail=_blocked_message(name, usage))
    removed_cfg = (await db.fee_component_configs.delete_many({"academic_year": name, "copy_untouched": True})).deleted_count
    await db.sessions.delete_one({"session_id": session_id, "is_active": {"$ne": True}})
    await create_audit_log("session", session_id, "delete", {"session_name": name, "fee_configurations_removed": removed_cfg}, admin)
    return {"message": f"Session {name} deleted.", "session_name": name, "fee_configurations_removed": removed_cfg}


@router.post("/sessions/{session_id}/activate")
async def activate_session(session_id: str, request: Request):
    """Admin: make this the active session; the previous active becomes inactive."""
    admin = await require_roles(UserRole.ADMIN)(request)
    sess = await db.sessions.find_one({"session_id": session_id}, {"_id": 0})
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")

    now_iso = _dt.now(_tz.utc).isoformat()
    # Demote whatever is currently active (back to archived/upcoming by date).
    async for cur in db.sessions.find({"is_active": True}, {"_id": 0, "session_id": 1, "session_name": 1}):
        await db.sessions.update_one(
            {"session_id": cur["session_id"]},
            {"$set": {"is_active": False, "status": _status_vs_active(cur["session_name"], sess), "updated_at": now_iso}},
        )
    # Promote the chosen one.
    await db.sessions.update_one(
        {"session_id": session_id},
        {"$set": {"is_active": True, "status": "active", "updated_at": now_iso}},
    )
    # Keep legacy school_settings in sync for any code still reading it.
    await db.school_settings.update_one(
        {"_id": "session"}, {"$set": {"active_session": sess["session_name"]}}, upsert=True
    )
    await create_audit_log("session", session_id, "activate", {"session_name": sess["session_name"]}, admin)
    return {"active_session": sess["session_name"], "session_id": session_id}


@router.post("/sessions/{session_id}/archive")
async def archive_session(session_id: str, request: Request):
    """Admin: archive (read-only) or reopen a session. Body: {archived: bool}."""
    admin = await require_roles(UserRole.ADMIN)(request)
    body = await request.json()
    archived = body.get("archived", True)
    sess = await db.sessions.find_one({"session_id": session_id}, {"_id": 0})
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    new_status = "archived" if archived else _derive_status(sess["session_name"], False, "upcoming")
    update = {"status": new_status, "updated_at": _dt.now(_tz.utc).isoformat()}
    # Ending (archiving) the active session clears its active flag — this is the
    # admin's way to close the current academic year so the next one can be
    # created. (Activating a session later restores a single active session.)
    if sess.get("is_active") and archived:
        update["is_active"] = False
    await db.sessions.update_one(
        {"session_id": session_id},
        {"$set": update},
    )
    await create_audit_log("session", session_id, "archive" if archived else "reopen",
                           {"session_name": sess["session_name"]}, admin)
    return await db.sessions.find_one({"session_id": session_id}, {"_id": 0})


# ─── Backward-compatible session endpoints (used by SessionContext) ───────────

@router.get("/settings/session")
async def get_active_session(request: Request):
    """Active session + available session names. Backed by the sessions collection."""
    await get_current_user(request)
    await _ensure_sessions_seeded()
    sessions = await db.sessions.find({}, {"_id": 0}).sort("session_name", -1).to_list(200)
    active = next((s["session_name"] for s in sessions if s.get("is_active")), None) or await _active_session_name()
    return {
        "active_session": active,
        "available_sessions": [s["session_name"] for s in sessions],
        "sessions": sessions,
    }


@router.put("/settings/session")
async def set_active_session(request: Request):
    """Admin: set active session by name (creates the session row if missing)."""
    admin = await require_roles(UserRole.ADMIN)(request)
    await _ensure_sessions_seeded()
    body = await request.json()
    name = _validate_session_name(body.get("active_session"))
    sess = await db.sessions.find_one({"session_name": name}, {"_id": 0})
    if not sess:
        sy = int(name.split("-")[0])
        now_iso = _dt.now(_tz.utc).isoformat()
        sess = {
            "session_id": f"sess_{_uuid.uuid4().hex[:12]}",
            "session_name": name,
            "start_date": f"{sy}-04-01", "end_date": f"{sy + 1}-03-31",
            "status": "active", "is_active": False,
            "created_at": now_iso, "updated_at": now_iso,
        }
        await db.sessions.insert_one(sess)
    # Reuse activate logic
    now_iso = _dt.now(_tz.utc).isoformat()
    await db.sessions.update_many({"is_active": True}, {"$set": {"is_active": False, "updated_at": now_iso}})
    for s in await db.sessions.find({"is_active": False}, {"_id": 0, "session_id": 1, "session_name": 1}).to_list(200):
        if s["session_name"] != name:
            await db.sessions.update_one({"session_id": s["session_id"]},
                {"$set": {"status": _derive_status(s["session_name"], False)}})
    await db.sessions.update_one({"session_name": name},
        {"$set": {"is_active": True, "status": "active", "updated_at": now_iso}})
    await db.school_settings.update_one({"_id": "session"}, {"$set": {"active_session": name}}, upsert=True)
    await create_audit_log("school_settings", "session", "update", {"active_session": name}, admin)
    return {"active_session": name}


# ─── Payment methods (admin-configurable) ─────────────────────────────────────
# Single source of truth for the fee collection method list. Stored in the DB so
# admins can add/rename/disable methods without a code change. `value` is what the
# backend/reports persist; `label` is what the UI shows. Two values carry special
# UI behaviour and must keep their value string if present: "split" (cash + online
# inputs) and "pos_terminal" (Ezetap POS flow, only wired in Fees Management).
_DEFAULT_PAYMENT_METHODS = [
    {"value": "cash", "label": "Cash", "requires_reference": False, "active": True},
    {"value": "cheque", "label": "Cheque", "requires_reference": True, "active": True},
    {"value": "bank_transfer", "label": "Bank Transfer", "requires_reference": True, "active": True},
    {"value": "online", "label": "Online / UPI", "requires_reference": True, "active": True},
    {"value": "split", "label": "Split (Cash + Online)", "requires_reference": False, "active": True},
    {"value": "pos_terminal", "label": "POS Terminal (Ezetap)", "requires_reference": False, "active": True},
]


async def _get_payment_methods() -> list:
    doc = await db.school_settings.find_one({"_id": "payment_methods"}, {"_id": 0})
    methods = (doc or {}).get("methods")
    if not methods:
        # Seed defaults on first read so the collection is editable from the UI.
        await db.school_settings.update_one(
            {"_id": "payment_methods"},
            {"$set": {"methods": _DEFAULT_PAYMENT_METHODS}},
            upsert=True,
        )
        methods = _DEFAULT_PAYMENT_METHODS
    return methods


@router.get("/settings/payment-methods")
async def get_payment_methods(request: Request):
    """Fee collection methods. Any logged-in user may read (collect dialogs need it)."""
    await get_current_user(request)
    return {"methods": await _get_payment_methods()}


@router.put("/settings/payment-methods")
async def update_payment_methods(request: Request):
    """Admin: replace the full payment-method list. Body: {methods: [{value,label,active,requires_reference}]}"""
    admin = await require_roles(UserRole.ADMIN)(request)
    body = await request.json()
    raw = body.get("methods")
    if not isinstance(raw, list) or not raw:
        raise HTTPException(status_code=400, detail="methods must be a non-empty list")

    cleaned, seen = [], set()
    for m in raw:
        if not isinstance(m, dict):
            raise HTTPException(status_code=400, detail="Each method must be an object")
        label = str(m.get("label") or "").strip()
        # Derive a stable machine value from the label when one isn't supplied.
        value = str(m.get("value") or "").strip().lower().replace(" ", "_")
        if not value:
            value = _re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
        if not label or not value:
            raise HTTPException(status_code=400, detail="Each method needs a label")
        if value in seen:
            raise HTTPException(status_code=400, detail=f"Duplicate payment method: {value}")
        seen.add(value)
        cleaned.append({
            "value": value,
            "label": label,
            "requires_reference": bool(m.get("requires_reference", value not in ("cash", "split"))),
            "active": bool(m.get("active", True)),
        })

    await db.school_settings.update_one(
        {"_id": "payment_methods"}, {"$set": {"methods": cleaned}}, upsert=True
    )
    await create_audit_log("school_settings", "payment_methods", "update",
                           {"count": len(cleaned)}, admin)
    return {"methods": cleaned}


@router.get("/settings/system")
async def get_system_status(request: Request):
    await require_roles(UserRole.ADMIN)(request)
    return {
        "stripe_configured": bool(os.environ.get("STRIPE_API_KEY")),
        "email_configured": bool(os.environ.get("RESEND_API_KEY")),
        "oauth_configured": bool(os.environ.get("OAUTH_SESSION_URL")),
    }


@router.put("/settings/change-password")
async def change_password(request: Request):
    user = await get_current_user(request)
    body = await request.json()

    current_password = body.get("current_password")
    new_password = body.get("new_password")

    if not current_password or not new_password:
        raise HTTPException(status_code=400, detail="current_password and new_password are required")
    from security import password_policy_error
    _pw_err = password_policy_error(new_password)
    if _pw_err:
        raise HTTPException(status_code=400, detail=_pw_err)

    full_user = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0})
    if not verify_password(current_password, full_user.get("password_hash", "")):
        logger.warning("Failed password change attempt for user %s", user["user_id"])
        raise HTTPException(status_code=401, detail="Current password is incorrect")

    await db.users.update_one(
        {"user_id": user["user_id"]},
        {"$set": {"password_hash": hash_password(new_password)}}
    )
    # Invalidate all refresh tokens — force re-login on all devices
    await revoke_all_refresh_tokens(user["user_id"])
    await create_audit_log("user", user["user_id"], "password_change", {}, user)
    logger.info("Password changed and all tokens revoked for user %s", user["user_id"])
    return {"message": "Password changed successfully"}
