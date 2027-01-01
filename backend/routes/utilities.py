from fastapi import APIRouter, Request, UploadFile, File, HTTPException
from fastapi.responses import FileResponse
from pathlib import Path
import uuid
import os

from auth_utils import get_current_user

from datetime import datetime, timezone
from database import db
from models import UserRole

router = APIRouter()

UPLOADS_DIR = Path(__file__).parent.parent / "uploads"
UPLOADS_DIR.mkdir(exist_ok=True)

ALLOWED_TYPES = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/jpg": ".jpg",
}
MAX_FILE_SIZE = 5 * 1024 * 1024  # 5 MB


@router.post("/upload")
async def upload_file(request: Request, file: UploadFile = File(...), doc_type: str = "document"):
    uploader = await get_current_user(request)

    # Passport photo must be an image; all other documents must be PDF
    is_photo = doc_type == "passport_photo"
    content_type = file.content_type or ""
    ext = ALLOWED_TYPES.get(content_type)
    if not ext:
        name_lower = (file.filename or "").lower()
        if name_lower.endswith(".pdf"):
            ext = ".pdf"
        elif name_lower.endswith((".jpg", ".jpeg")):
            ext = ".jpg"
        elif name_lower.endswith(".png"):
            ext = ".png"
        else:
            raise HTTPException(
                status_code=400,
                detail="Only PDF, JPG, and PNG files are allowed"
            )

    if is_photo and ext == ".pdf":
        raise HTTPException(status_code=400, detail="Passport photo must be an image (JPG or PNG).")
    if not is_photo and ext != ".pdf":
        raise HTTPException(status_code=400, detail="Documents must be uploaded as PDF. For passport photo, upload JPG or PNG.")

    data = await file.read()
    if len(data) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail="File too large. Maximum size is 5 MB")

    safe_name = f"{uuid.uuid4().hex}{ext}"
    dest = UPLOADS_DIR / safe_name
    dest.write_bytes(data)
    # who uploaded it: that user (and admins / accountants) may view a file that is not yet attached to a record
    await db.file_uploads.insert_one({
        "filename": safe_name, "uploaded_by": uploader["user_id"], "doc_type": doc_type,
        "original_name": file.filename or safe_name, "created_at": datetime.now(timezone.utc).isoformat()})

    backend_url = os.environ.get("BACKEND_URL", "http://localhost:8000")
    file_url = f"{backend_url}/uploads/{safe_name}"

    return {"file_url": file_url, "file_name": file.filename or safe_name}


async def can_view_file(user: dict, filename: str) -> bool:
    """May `user` open the uploaded file `filename`?

    * admin: always.
    * A student document (birth certificate, ID, TC ...): accountant; the student themself; their parent; a teacher of that
      student's class. A document still attached to an unfinished admission: the user who started it (and accountants).
    * A syllabus file: any signed-in user.
    * A file not attached to anything yet: the user who uploaded it, and accountants.
    """
    import re as _re
    from auth_utils import teacher_can_see_student
    role = user.get("role")
    if role == UserRole.ADMIN:
        return True
    ref = {"$regex": _re.escape(filename) + "$"}

    for doc in await db.student_documents.find({"file_url": ref}, {"_id": 0}).to_list(20):
        if role == UserRole.ACCOUNTANT:
            return True
        if doc.get("student_id"):
            stu = await db.students.find_one({"student_id": doc["student_id"]}, {"_id": 0})
            if not stu:
                continue
            if role == UserRole.STUDENT and stu.get("user_id") == user["user_id"]:
                return True
            if role == UserRole.PARENT and stu.get("parent_id") == user["user_id"]:
                return True
            if role == UserRole.TEACHER and await teacher_can_see_student(user["user_id"], stu):
                return True
        if doc.get("onboarding_id"):
            onb = await db.onboarding.find_one({"onboarding_id": doc["onboarding_id"]}, {"_id": 0, "created_by": 1})
            if onb and onb.get("created_by") == user["user_id"]:
                return True
    if await db.syllabus.find_one({"file_url": ref}, {"_id": 1}):
        return True
    upload = await db.file_uploads.find_one({"filename": filename}, {"_id": 0, "uploaded_by": 1})
    if upload and upload.get("uploaded_by") == user["user_id"]:
        return True
    return role == UserRole.ACCOUNTANT and not await db.student_documents.find_one({"file_url": ref}, {"_id": 1}) and not upload


@router.get("/file-view/{filename}")
async def view_uploaded_file(filename: str, request: Request):
    """Authenticated file view - serves an uploaded document through the API, after checking this user may see THIS file."""
    user = await get_current_user(request)
    # Prevent path traversal
    safe = Path(filename).name
    if safe != filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
    path = UPLOADS_DIR / safe
    if not path.exists():
        raise HTTPException(status_code=404, detail="File not found")
    if not await can_view_file(user, safe):
        import logging
        logging.getLogger(__name__).warning("File access denied: user=%s role=%s file=%s", user.get("user_id"), user.get("role"), safe)
        raise HTTPException(status_code=403, detail="You do not have access to this file.")
    import mimetypes
    mime, _ = mimetypes.guess_type(str(path))
    return FileResponse(path, media_type=mime or "application/octet-stream",
                        headers={"Content-Disposition": f"inline; filename={safe}",
                                 "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/subjects")
async def get_subjects(request: Request):
    await get_current_user(request)
    return [
        "English", "Hindi", "Mathematics", "Science", "Social Science",
        "Physics", "Chemistry", "Biology", "Computer Science",
        "Economics", "Accountancy", "Business Studies", "History",
        "Geography", "Political Science", "Physical Education"
    ]


@router.get("/departments")
async def get_departments(request: Request):
    await get_current_user(request)
    return [
        "Teaching", "Administration", "Accounts", "IT",
        "Sports", "Library", "Laboratory", "Transport", "Security"
    ]
