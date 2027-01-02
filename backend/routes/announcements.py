from fastapi import APIRouter, HTTPException, Request, UploadFile, File, Form
from typing import Optional
from datetime import datetime, timezone, timedelta
from pathlib import Path
import os
import uuid

from database import db
from models import UserRole, Announcement, VoiceNote
from auth_utils import get_current_user, require_roles, create_audit_log, request_session, session_date_bounds, enforce_session_scope
from routes.fees import active_session, ensure_session_writable

VOICE_NOTES_DIR = Path(__file__).parent.parent / "uploads" / "voice_notes"
VOICE_NOTES_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_AUDIO_MIME = {
    "audio/webm", "audio/ogg", "audio/mp4", "audio/x-m4a",
    "audio/mpeg", "audio/wav", "audio/aac",
}
MAX_VOICE_NOTE_BYTES = 5 * 1024 * 1024  # 5 MB

# Files that can be attached to an announcement: pictures and PDFs, viewed in the page (never offered for download)
ATTACH_DIR = Path(__file__).parent.parent / "uploads" / "announcement_files"
ATTACH_DIR.mkdir(parents=True, exist_ok=True)
ATTACH_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "application/pdf": ".pdf"}
MAX_ATTACH_BYTES = 10 * 1024 * 1024   # 10 MB each
MAX_ATTACHMENTS = 5
MAX_PDF_PAGES = 40

router = APIRouter()


def _public(ann: dict) -> dict:
    """An announcement as the API returns it: its files are listed by id, name, type and size; where they are stored stays private."""
    if ann and ann.get("attachments"):
        ann = {**ann, "attachments": [{k: a.get(k) for k in ("file_id", "name", "mime", "size")} for a in ann["attachments"]]}
    return ann

# Fields an edit may change. Everything else (announcement_id, created_by, academic_year, is_active, created_at ...) is ignored.
EDITABLE_ANNOUNCEMENT_FIELDS = ("title", "content", "priority", "target_type", "target_value", "target_audiences", "target_section", "voice_note_id")


# Announcements aimed at a class, a department or one person are reached only through that aim. `target_audiences` ("students",
# "parents" ...) then says WHICH of those people, it never widens who gets it - without this a class announcement that lists
# "student" reached the students of every class.
_NOT_SCOPED = {"$nin": ["class", "department", "user"]}


def _named_in(role: str) -> dict:
    """The announcement names this role (or names nobody in particular, meaning everyone it is aimed at)."""
    return {"$in": [None, [], role]}


async def _audience_query(user: dict) -> dict:
    """The Mongo query for the announcements this user is an audience of (an admin sees them all)."""
    query = {"is_active": True}

    if user["role"] == UserRole.STUDENT:
        student = await db.students.find_one({"user_id": user["user_id"]}, {"_id": 0, "class_name": 1, "section": 1, "student_id": 1})
        student_class = student.get("class_name") if student else None
        query["$or"] = [
            {"target_type": "all"},
            {"target_type": "student"},
            {"target_audiences": "student", "target_type": _NOT_SCOPED},
            {"target_type": "user", "target_value": user["user_id"]},
        ]
        if student_class:
            # a class announcement with no section is for the whole class; with a section, only for that section
            student_section = student.get("section") if student else None
            query["$or"].append({"target_type": "class", "target_value": student_class,
                                 "target_section": {"$in": [None, "", student_section]}, "target_audiences": _named_in("student")})
        if student:
            query["$or"].append({"target_value": student.get("student_id")})
    elif user["role"] == UserRole.PARENT:
        children = await db.students.find({"parent_id": user["user_id"]}, {"_id": 0, "class_name": 1, "section": 1}).to_list(20)
        child_places = {(c["class_name"], c.get("section")) for c in children if c.get("class_name")}
        query["$or"] = [
            {"target_type": "all"},
            {"target_type": "parent"},
            {"target_audiences": "parent", "target_type": _NOT_SCOPED},
        ]
        for cls, sec in child_places:
            query["$or"].append({"target_type": "class", "target_value": cls, "target_section": {"$in": [None, "", sec]},
                                 "target_audiences": _named_in("parent")})
    elif user["role"] == UserRole.TEACHER:
        emp = await db.employees.find_one({"user_id": user["user_id"]}, {"_id": 0, "department": 1})
        user_dept = emp.get("department") if emp else None
        or_clauses = [
            {"target_type": "all"},
            {"target_type": "teacher"},
            {"target_audiences": "teacher", "target_type": {"$ne": "department"}},
            {"target_audiences": "employee", "target_type": {"$ne": "department"}},
            {"target_type": "user", "target_value": user["user_id"]},
        ]
        if user_dept:
            or_clauses.append({"target_type": "department", "target_value": user_dept})
        query["$or"] = or_clauses
    elif user["role"] == UserRole.ACCOUNTANT:
        emp = await db.employees.find_one({"user_id": user["user_id"]}, {"_id": 0, "department": 1})
        user_dept = emp.get("department") if emp else None
        or_clauses = [
            {"target_type": "all"},
            {"target_audiences": "employee", "target_type": {"$ne": "department"}},
            {"target_type": "user", "target_value": user["user_id"]},
        ]
        if user_dept:
            or_clauses.append({"target_type": "department", "target_value": user_dept})
        query["$or"] = or_clauses
    return query


async def can_see_announcement(user: dict, announcement_id: str) -> bool:
    """May this user open this announcement (and so its files and voice note)? Admin, the person who wrote it, or someone it was
    addressed to."""
    ann = await db.announcements.find_one({"announcement_id": announcement_id}, {"_id": 0, "created_by": 1, "is_active": 1})
    if not ann or not ann.get("is_active", True):
        return False
    if user["role"] == UserRole.ADMIN or ann.get("created_by") == user["user_id"]:
        return True
    q = await _audience_query(user)
    return bool(await db.announcements.find_one({**q, "announcement_id": announcement_id}, {"_id": 1}))


@router.post("/announcements")
async def create_announcement(request: Request):
    user = await require_roles(UserRole.ADMIN, UserRole.TEACHER)(request)
    body = await request.json()

    # Tag the announcement with the session the admin is operating in, so it
    # belongs to (and shows under) that academic year. Past (archived) years are
    # read-only — block creating data while viewing them.
    body.pop("academic_year", None)
    body.pop("attachments", None)        # files are added only through the upload endpoint
    # a section only means something together with a class
    body["target_section"] = (str(body.get("target_section") or "").strip() or None) if body.get("target_type") == "class" else None
    # A teacher (non-admin) can only create in the active session; an admin
    # creates in the session they are viewing. Prevents a hand-crafted header
    # from stamping an announcement into a past session.
    academic_year = await enforce_session_scope(user, request)
    await ensure_session_writable(academic_year)
    announcement = Announcement(**body, created_by=user["user_id"], academic_year=academic_year)
    ann_dict = announcement.model_dump()
    ann_dict["created_at"] = ann_dict["created_at"].isoformat()

    await db.announcements.insert_one(ann_dict)
    ann_dict.pop("_id", None)
    return ann_dict


@router.get("/announcements")
async def get_announcements(
    request: Request,
    target_type: Optional[str] = None,
    target_value: Optional[str] = None
):
    user = await get_current_user(request)
    query = await _audience_query(user)

    if target_type:
        if user["role"] in [UserRole.ADMIN, UserRole.TEACHER, UserRole.ACCOUNTANT]:
            query["target_type"] = target_type
    if target_value:
        if user["role"] in [UserRole.ADMIN, UserRole.TEACHER, UserRole.ACCOUNTANT]:
            query["target_value"] = target_value

    announcements = await db.announcements.find(query, {"_id": 0}).sort("created_at", -1).to_list(100)
    return [_public(a) for a in announcements]


@router.get("/announcements/unread-count")
async def unread_announcement_count(request: Request):
    """How many announcements for this user are newer than the last time they opened the Announcements page (their own posts are not
    counted). A user who has never opened it gets the last 7 days, so the badge is not a flood of old notices."""
    user = await get_current_user(request)
    doc = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "announcements_seen_at": 1}) or {}
    since = doc.get("announcements_seen_at") or (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    query = await _audience_query(user)
    query["created_at"] = {"$gt": since}
    query["created_by"] = {"$ne": user["user_id"]}
    return {"count": await db.announcements.count_documents(query)}


@router.post("/announcements/mark-seen")
async def mark_announcements_seen(request: Request):
    """The user has opened the Announcements page: everything up to now counts as read."""
    user = await get_current_user(request)
    await db.users.update_one({"user_id": user["user_id"]}, {"$set": {"announcements_seen_at": datetime.now(timezone.utc).isoformat()}})
    return {"ok": True}


@router.put("/announcements/{announcement_id}")
async def update_announcement(announcement_id: str, request: Request):
    user = await require_roles(UserRole.ADMIN, UserRole.TEACHER)(request)
    body = await request.json()

    existing = await db.announcements.find_one({"announcement_id": announcement_id}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=404, detail="Announcement not found")

    # PARTIAL update: only the fields that were actually sent, and only editable ones (not id / author / session / status).
    # In particular the audience (target_type / target_value / target_audiences) is left exactly as it is unless the caller
    # sends it - editing a title must never widen who can read the announcement.
    changes = {k: body[k] for k in EDITABLE_ANNOUNCEMENT_FIELDS if k in body}
    if changes:
        await db.announcements.update_one({"announcement_id": announcement_id}, {"$set": changes})
        await create_audit_log("announcement", announcement_id, "update",
                               {k: {"old": existing.get(k), "new": v} for k, v in changes.items() if existing.get(k) != v}, user)
    return _public(await db.announcements.find_one({"announcement_id": announcement_id}, {"_id": 0}))


@router.delete("/announcements/{announcement_id}")
async def delete_announcement(announcement_id: str, request: Request):
    """Soft-delete an announcement. Any admin or teacher may delete. (#23)"""
    user = await require_roles(UserRole.ADMIN, UserRole.TEACHER)(request)
    ann = await db.announcements.find_one({"announcement_id": announcement_id}, {"_id": 0})
    if not ann:
        raise HTTPException(status_code=404, detail="Announcement not found")
    if not ann.get("is_active", True):
        raise HTTPException(status_code=400, detail="Announcement is already deleted")

    await db.announcements.update_one(
        {"announcement_id": announcement_id},
        {"$set": {
            "is_active": False,
            "deleted_at": datetime.now(timezone.utc).isoformat(),
            "deleted_by": user["user_id"],
        }}
    )
    await create_audit_log("announcement", announcement_id, "deactivate", {
        "title": ann.get("title", ""),
        "audience": ann.get("audience"),
        "created_by": ann.get("created_by"),
    }, user)
    return {"message": "Announcement deleted", "announcement_id": announcement_id}


@router.post("/announcements/{announcement_id}/voice-note")
async def attach_voice_note_to_announcement(
    announcement_id: str,
    request: Request,
    file: UploadFile = File(...),
    duration_seconds: Optional[float] = Form(None),
):
    """
    Attach a voice note audio file to an existing announcement.
    Roles: admin, teacher. Max 5 MB. Accepted: webm/ogg/mp4/m4a/mpeg/wav/aac.
    """
    user = await require_roles(UserRole.ADMIN, UserRole.TEACHER)(request)

    ann = await db.announcements.find_one({"announcement_id": announcement_id}, {"_id": 0})
    if not ann:
        raise HTTPException(status_code=404, detail="Announcement not found.")

    # Validate MIME type from Content-Type header (never trust filename alone)
    content_type = file.content_type or ""
    if content_type not in ALLOWED_AUDIO_MIME:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported audio type '{content_type}'. Accepted: webm, ogg, mp4, m4a, mpeg, wav, aac."
        )

    data = await file.read()
    if len(data) > MAX_VOICE_NOTE_BYTES:
        raise HTTPException(status_code=413, detail="Voice note exceeds 5 MB limit.")
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    ext = content_type.split("/")[-1].replace("x-", "").replace("mpeg", "mp3")
    filename = f"{uuid.uuid4().hex}.{ext}"
    file_path = VOICE_NOTES_DIR / filename
    file_path.write_bytes(data)

    vn = VoiceNote(
        entity_type="announcement",
        entity_id=announcement_id,
        uploaded_by=user["user_id"],
        file_path=f"uploads/voice_notes/{filename}",
        file_size=len(data),
        duration_seconds=duration_seconds,
        mime_type=content_type,
    )
    vn_dict = vn.model_dump()
    vn_dict["created_at"] = vn_dict["created_at"].isoformat()
    await db.voice_notes.insert_one(vn_dict)

    await db.announcements.update_one(
        {"announcement_id": announcement_id},
        {"$set": {"voice_note_id": vn.voice_note_id}}
    )

    return {
        "voice_note_id": vn.voice_note_id,
        "url": f"/api/media/voice-notes/{vn.voice_note_id}",
        "file_size": len(data),
        "mime_type": content_type,
    }


# ── Files on an announcement: upload, remove, and VIEW-ONLY serving ───────────────────────────────

def _check_image(data: bytes) -> bool:
    try:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
        return True
    except Exception:
        return False


@router.post("/announcements/{announcement_id}/attachments")
async def add_attachment(announcement_id: str, request: Request, file: UploadFile = File(...)):
    """Attach a picture or PDF (10 MB, up to 5 per announcement). Admin / teacher."""
    user = await require_roles(UserRole.ADMIN, UserRole.TEACHER)(request)
    ann = await db.announcements.find_one({"announcement_id": announcement_id}, {"_id": 0})
    if not ann or not ann.get("is_active", True):
        raise HTTPException(status_code=404, detail="Announcement not found.")
    if len(ann.get("attachments") or []) >= MAX_ATTACHMENTS:
        raise HTTPException(status_code=400, detail=f"An announcement can have at most {MAX_ATTACHMENTS} files.")
    mime = (file.content_type or "").lower()
    if mime not in ATTACH_TYPES:
        raise HTTPException(status_code=400, detail="Only pictures (JPG, PNG, WebP, GIF) and PDF files can be attached.")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The file is empty.")
    if len(data) > MAX_ATTACH_BYTES:
        raise HTTPException(status_code=413, detail="The file is larger than 10 MB.")
    # trust the content, not the label
    if mime == "application/pdf":
        if not data.startswith(b"%PDF"):
            raise HTTPException(status_code=400, detail="That is not a valid PDF file.")
    elif not _check_image(data):
        raise HTTPException(status_code=400, detail="That is not a valid picture.")
    file_id = f"af_{uuid.uuid4().hex[:12]}"
    stored = f"{file_id}{ATTACH_TYPES[mime]}"
    (ATTACH_DIR / stored).write_bytes(data)
    name = Path(file.filename or "file").name[:120] or "file"
    entry = {"file_id": file_id, "name": name, "mime": mime, "size": len(data), "stored": stored, "uploaded_by": user["user_id"],
             "uploaded_at": datetime.now(timezone.utc).isoformat()}
    await db.announcements.update_one({"announcement_id": announcement_id}, {"$push": {"attachments": entry}})
    await create_audit_log("announcement", announcement_id, "attach_file", {"file": name, "size": len(data), "type": mime}, user)
    return {k: entry[k] for k in ("file_id", "name", "mime", "size")}


@router.delete("/announcements/{announcement_id}/attachments/{file_id}")
async def remove_attachment(announcement_id: str, file_id: str, request: Request):
    """Take a file off an announcement (it is deleted from the server too). Admin / teacher."""
    user = await require_roles(UserRole.ADMIN, UserRole.TEACHER)(request)
    ann = await db.announcements.find_one({"announcement_id": announcement_id}, {"_id": 0})
    att = next((a for a in (ann or {}).get("attachments") or [] if a.get("file_id") == file_id), None)
    if not att:
        raise HTTPException(status_code=404, detail="File not found on this announcement.")
    await db.announcements.update_one({"announcement_id": announcement_id}, {"$pull": {"attachments": {"file_id": file_id}}})
    try:
        (ATTACH_DIR / att["stored"]).unlink(missing_ok=True)
    except OSError:
        pass
    await create_audit_log("announcement", announcement_id, "remove_file", {"file": att.get("name")}, user)
    return {"message": "File removed", "file_id": file_id}


async def _attachment_for(announcement_id: str, file_id: str, request: Request):
    user = await get_current_user(request)
    gone = await db.announcements.find_one({"announcement_id": announcement_id}, {"_id": 0, "is_active": 1})
    if not gone or not gone.get("is_active", True):
        raise HTTPException(status_code=404, detail="This announcement is no longer available (it was deleted).")
    if not await can_see_announcement(user, announcement_id):
        raise HTTPException(status_code=403, detail="You do not have access to this file.")
    ann = await db.announcements.find_one({"announcement_id": announcement_id}, {"_id": 0, "attachments": 1})
    att = next((a for a in (ann or {}).get("attachments") or [] if a.get("file_id") == file_id), None)
    path = (ATTACH_DIR / att["stored"]) if att else None
    if not att or not path.exists():
        raise HTTPException(status_code=404, detail="File not found.")
    return user, att, path


_VIEW_ONLY_HEADERS = {"Content-Disposition": "inline", "Cache-Control": "private, no-store, max-age=0", "X-Content-Type-Options": "nosniff"}


@router.get("/announcements/{announcement_id}/attachments/{file_id}")
async def view_attachment(announcement_id: str, file_id: str, request: Request):
    """A picture on an announcement, for viewing in the page. Only someone the announcement is for (or its writer / an admin) gets it.
    PDFs are not sent as a file: their pages come from /pages/{n} as pictures."""
    from fastapi.responses import FileResponse
    _user, att, path = await _attachment_for(announcement_id, file_id, request)
    if att["mime"] == "application/pdf":
        raise HTTPException(status_code=400, detail="A PDF is shown page by page.")
    return FileResponse(path, media_type=att["mime"], headers=_VIEW_ONLY_HEADERS)


@router.get("/announcements/{announcement_id}/attachments/{file_id}/pages")
async def attachment_pages(announcement_id: str, file_id: str, request: Request):
    """How many pages a PDF attachment has (at most 40 are shown)."""
    _user, att, path = await _attachment_for(announcement_id, file_id, request)
    if att["mime"] != "application/pdf":
        return {"pages": 1}
    try:
        import pymupdf
    except ImportError:
        raise HTTPException(status_code=501, detail="PDF viewing is not available on this server.")
    with pymupdf.open(str(path)) as doc:
        return {"pages": min(doc.page_count, MAX_PDF_PAGES), "total_pages": doc.page_count}


@router.get("/announcements/{announcement_id}/attachments/{file_id}/pages/{page}")
async def attachment_page_image(announcement_id: str, file_id: str, page: int, request: Request):
    """One page of a PDF attachment, drawn as a picture."""
    from fastapi.responses import Response
    _user, att, path = await _attachment_for(announcement_id, file_id, request)
    if att["mime"] != "application/pdf":
        raise HTTPException(status_code=400, detail="Not a PDF.")
    try:
        import pymupdf
    except ImportError:
        raise HTTPException(status_code=501, detail="PDF viewing is not available on this server.")
    with pymupdf.open(str(path)) as doc:
        if page < 1 or page > min(doc.page_count, MAX_PDF_PAGES):
            raise HTTPException(status_code=404, detail="No such page.")
        png = doc[page - 1].get_pixmap(matrix=pymupdf.Matrix(1.8, 1.8), alpha=False).tobytes("png")
    return Response(content=png, media_type="image/png", headers=_VIEW_ONLY_HEADERS)
