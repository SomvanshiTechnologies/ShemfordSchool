"""
Shemford Futuristic School — Auth Utilities

Security standards:
- Passwords hashed with bcrypt (cost factor 12)
- JWT HS256 access tokens (configurable expiry, default 15 min)
- Refresh tokens: opaque 256-bit random token, stored in DB, rotate on use
- JTI blocklist: revoked access tokens stored in DB with TTL index
- Atomic admission number generation (no race condition)
- No plaintext passwords stored
- All critical actions audit-logged
"""
import bcrypt
import re
import jwt
import os
import uuid
import secrets
import logging
from datetime import datetime, timezone, timedelta
from fastapi import HTTPException, Request
from database import db
from models import UserRole, AuditLog

logger = logging.getLogger(__name__)

JWT_SECRET = os.environ.get("JWT_SECRET")
if not JWT_SECRET:
    raise RuntimeError("JWT_SECRET environment variable is required and must not be empty")

JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_MINUTES = int(os.environ.get("ACCESS_TOKEN_MINUTES", "15"))
REFRESH_TOKEN_DAYS = int(os.environ.get("REFRESH_TOKEN_DAYS", "30"))


# ─── Password utilities ────────────────────────────────────────────────────────

def hash_password(password: str) -> str:
    """Hash password with bcrypt cost factor 12."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")


def student_default_password(date_of_birth) -> str:
    """A student's default password: their date of birth as DDMMYYYY.
    Returns "" when the DOB is missing or unparseable so callers can fall back.
    """
    raw = str(date_of_birth or "").strip()[:10]
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(raw, fmt).strftime("%d%m%Y")
        except ValueError:
            pass
    return ""


def verify_password(password: str, hashed: str) -> bool:
    """Verify a password against its bcrypt hash."""
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


# ─── Access token (JWT) utilities ──────────────────────────────────────────────

def create_jwt_token(user_id: str, role: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "user_id": user_id,
        "role": role,
        "iat": now,
        "exp": now + timedelta(minutes=ACCESS_TOKEN_MINUTES),
        "jti": uuid.uuid4().hex,  # unique token ID for revocation
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_jwt_token(token: str) -> dict:
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Session expired. Please log in again.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid authentication token.")


# ─── Refresh token utilities ───────────────────────────────────────────────────

async def create_refresh_token_db(user_id: str, role: str) -> str:
    """
    Generate a new opaque refresh token, persist to DB, and return the raw token.
    Old un-revoked tokens for the same user are left intact (multi-device support).
    """
    token = secrets.token_urlsafe(48)  # 48 bytes → 64-char URL-safe string
    expires_at = datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_DAYS)
    await db.refresh_tokens.insert_one({
        "token": token,
        "user_id": user_id,
        "role": role,
        "is_revoked": False,
        "created_at": datetime.now(timezone.utc),
        "expires_at": expires_at,   # BSON date — TTL index will auto-clean
    })
    return token


async def verify_refresh_token(token: str) -> dict:
    """
    Validate a refresh token.
    Returns the stored document on success.
    Raises 401 if invalid, revoked, or expired.
    """
    doc = await db.refresh_tokens.find_one({"token": token, "is_revoked": False}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token.")
    expires_at = doc.get("expires_at")
    if isinstance(expires_at, str):
        expires_at = datetime.fromisoformat(expires_at)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="Refresh token has expired. Please log in again.")
    return doc


async def revoke_refresh_token(token: str) -> None:
    """Mark a single refresh token as revoked."""
    await db.refresh_tokens.update_one({"token": token}, {"$set": {"is_revoked": True}})


async def revoke_all_refresh_tokens(user_id: str) -> None:
    """Revoke all refresh tokens for a user (e.g., on password change or admin action)."""
    await db.refresh_tokens.update_many(
        {"user_id": user_id, "is_revoked": False},
        {"$set": {"is_revoked": True}}
    )


# ─── JTI blocklist (revoked access tokens) ────────────────────────────────────

async def revoke_jti(jti: str, expires_at: datetime) -> None:
    """
    Add a JTI to the blocklist until its natural expiry.
    TTL index on the collection automatically removes the document after expiry.
    Idempotent — inserting a duplicate JTI is silently ignored.
    """
    try:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        await db.jti_blocklist.insert_one({
            "jti": jti,
            "expires_at": expires_at,   # BSON date for TTL index
        })
    except Exception:
        # DuplicateKeyError means it was already revoked — safe to ignore
        pass


async def is_jti_revoked(jti: str) -> bool:
    """Return True if the JTI is present in the blocklist."""
    doc = await db.jti_blocklist.find_one({"jti": jti}, {"_id": 1})
    return doc is not None


# ─── Current user extraction ───────────────────────────────────────────────────

async def get_current_user(request: Request) -> dict:
    """
    Extract and validate the current user from:
    1. session_token cookie (OAuth / web sessions)
    2. Authorization: Bearer <jwt> header (API / mobile)

    For JWT tokens: also checks the JTI blocklist so revoked tokens
    (e.g., from logout) are rejected even within their validity window.
    """
    token = request.cookies.get("session_token")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:]

    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")

    # Try session-token lookup first (OAuth flow)
    session = await db.user_sessions.find_one({"session_token": token}, {"_id": 0})
    if session:
        expires_at = session.get("expires_at")
        if isinstance(expires_at, str):
            expires_at = datetime.fromisoformat(expires_at)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at < datetime.now(timezone.utc):
            raise HTTPException(status_code=401, detail="Session expired. Please log in again.")
        user = await db.users.find_one({"user_id": session["user_id"]}, {"_id": 0, "password_hash": 0})
        if not user:
            raise HTTPException(status_code=401, detail="User account not found.")
        if not user.get("is_active", True):
            raise HTTPException(status_code=403, detail="Account is deactivated. Contact admin.")
        return user

    # Fall back to JWT
    payload = decode_jwt_token(token)

    # Check JTI blocklist — catches tokens invalidated by logout before expiry
    jti = payload.get("jti")
    if jti and await is_jti_revoked(jti):
        raise HTTPException(status_code=401, detail="Token has been revoked. Please log in again.")

    user = await db.users.find_one({"user_id": payload["user_id"]}, {"_id": 0, "password_hash": 0})
    if not user:
        raise HTTPException(status_code=401, detail="User account not found.")
    if not user.get("is_active", True):
        raise HTTPException(status_code=403, detail="Account is deactivated. Contact admin.")
    return user


# ─── Role-based access control ────────────────────────────────────────────────

def can_give_discount(user: dict) -> bool:
    """Admins always may give a discount. An accountant may only when an admin has switched that on for the account."""
    role = user.get("role")
    return role == UserRole.ADMIN or (role == UserRole.ACCOUNTANT and bool(user.get("can_apply_discount")))


async def require_discount_access(request: Request) -> dict:
    """Dependency for anything that gives a discount: the caller must be an admin, or an accountant with the switch on."""
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    if not can_give_discount(user):
        raise HTTPException(status_code=403, detail="Giving discounts is switched off for your account. Ask an admin to enable it.")
    return user


def require_roles(*roles):
    """
    FastAPI dependency that validates the caller has one of the specified roles.
    Usage: user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    """
    async def role_checker(request: Request):
        user = await get_current_user(request)
        if user["role"] not in roles:
            raise HTTPException(
                status_code=403,
                detail=f"Access denied. Required role(s): {', '.join(roles)}. Your role: {user['role']}"
            )
        return user
    return role_checker


# ─── Session scoping ───────────────────────────────────────────────────────────

import re as _re


def request_session(request: Request):
    """The academic session the client is operating in.

    The frontend attaches the session the admin is currently viewing as the
    `X-Academic-Year` header on every request (see lib/api.js). This is the
    single source of truth for "which session are we in" — endpoints use it to
    scope reads and to tag writes, so selecting a session makes the whole
    platform operate in that academic year.

    Returns the YYYY-YYYY string, or None when absent/invalid so callers can
    fall back to the server-side active session.
    """
    val = (request.headers.get("X-Academic-Year") or "").strip()
    return val if _re.match(r"^\d{4}-\d{4}$", val) else None


def session_date_bounds(academic_year):
    """(start, end) YYYY-MM-DD for an academic year (Indian: Apr 1 → Mar 31).
    Used to scope time-stamped collections that have no academic_year field
    (announcements, issues, messages, audit logs) by their created_at date."""
    m = _re.match(r"^(\d{4})-(\d{4})$", academic_year or "")
    if not m:
        return None, None
    return f"{m.group(1)}-04-01", f"{m.group(2)}-03-31"


async def active_session_name():
    """The school's current active session name — used to stamp new writes with
    their owning session (`academic_year`). Reads the sessions collection first,
    then the legacy school_settings doc."""
    try:
        s = await db.sessions.find_one({"is_active": True}, {"_id": 0, "session_name": 1})
        if s and s.get("session_name"):
            return s["session_name"]
    except Exception:
        pass
    try:
        d = await db.school_settings.find_one({"_id": "session"}, {"_id": 0, "active_session": 1})
        if d and d.get("active_session"):
            return d["active_session"]
    except Exception:
        pass
    return None


def session_year_filter(request):
    """Filter scoping a session-tagged collection (issues, messages, audit) to
    the session the client is operating in, by `academic_year` — TRUE session
    ownership, not created_at. Returns {} when no session is selected."""
    ay = request_session(request)
    return {"academic_year": ay} if ay else {}


async def enforce_session_scope(user, request, requested=None, *, admin_all_sessions=False):
    """Resolve the academic session a request may be scoped to, enforcing that
    ONLY admins and accountants can view a NON-active session.

    The UI exposes the session switcher to admins and accountants (Layout.js); every
    other role should never be operating outside the active session. This is the
    matching server-side guard: it prevents a non-admin from reaching a past
    session by hand-crafting an `academic_year` query param or an
    `X-Academic-Year` header.

    Behaviour is designed to preserve each endpoint's *existing admin*
    resolution while only clamping non-admins:
      - ADMIN / ACCOUNTANT: the requested session (param or X-Academic-Year header) passes
        through unchanged. When an admin requests nothing, the fallback matches
        the endpoint's original default — the active session, or None (i.e. no
        academic_year filter → all sessions) when ``admin_all_sessions=True``.
      - Any other role: always the active session, regardless of what was requested.
    (Creating, editing, activating, reopening and deleting sessions stays admin-only in routes/settings.py.)

    Pass the caller's resolved ``user`` and the endpoint's optional
    ``academic_year`` param as ``requested``."""
    asked = (requested or request_session(request) or "").strip() or None
    if asked and asked.lower() in ("all", "*", "__all__"):
        # an explicit "all sessions": report date ranges are not tied to one session. Honoured only for admin / accountant on
        # endpoints that support all sessions; anywhere else it is ignored and the usual default applies.
        asked = None
        if user and user.get("role") in (UserRole.ADMIN, UserRole.ACCOUNTANT) and admin_all_sessions:
            return None
    if user and user.get("role") in (UserRole.ADMIN, UserRole.ACCOUNTANT):
        if asked:
            return asked
        return None if admin_all_sessions else await active_session_name()
    # Other roles: ignore any requested past session — pin to the active session.
    return await active_session_name()


async def session_year_filter_for(user, request):
    """Role-aware `session_year_filter`: scope a session-tagged collection by
    `academic_year`, pinning non-admins to the active session (admins keep the
    session they are viewing; no session selected → {} = all sessions)."""
    ay = await enforce_session_scope(user, request, admin_all_sessions=True)
    return {"academic_year": ay} if ay else {}


async def session_window_for(user, request):
    """Role-aware `session_window`: (start, end) YYYY-MM-DD for the session the
    request scopes to, pinning non-admins to the active session. The active
    session extends to today (its present month must show)."""
    from datetime import datetime as _dt
    ay = await enforce_session_scope(user, request, admin_all_sessions=True)
    if not ay:
        return None, None
    start, end = session_date_bounds(ay)
    if not start:
        return None, None
    today = _dt.now().strftime("%Y-%m-%d")
    if (await active_session_name()) == ay and today > end:
        end = today
    return start, end


async def session_window(request):
    """(start, end) YYYY-MM-DD for the session the client is operating in, with
    the active session extended to today. Used to scope entities by an active
    period (e.g. employees by joining/left dates, users by created/deactivated).
    Returns (None, None) when no session is selected."""
    from datetime import datetime as _dt
    ay = request_session(request)
    if not ay:
        return None, None
    start, end = session_date_bounds(ay)
    if not start:
        return None, None
    today = _dt.now().strftime("%Y-%m-%d")
    try:
        active = await db.sessions.find_one({"is_active": True}, {"_id": 0, "session_name": 1})
        if active and active.get("session_name") == ay and today > end:
            end = today
    except Exception:
        pass
    return start, end


async def ensure_active_session(request):
    """Returns the active session name.

    Write-blocking on non-active sessions has been intentionally DISABLED — every
    academic session is fully editable and behaves exactly like the active session
    (admins may back-fill / adjust attendance, marks, fees, payroll, admissions, …
    for any year). Reads stay scoped per session via the X-Academic-Year header.
    Kept as a no-op so existing call sites need no change.
    """
    return await active_session_name()


async def session_created_at_filter(request):
    """Mongo filter on `created_at` scoping a time-stamped collection (issues,
    messages, audit) to the session the client is operating in.

    Session time rules:
    - The CURRENT ACTIVE session is the live workspace, so it extends to today()
      (its academic year nominally ends Mar 31, but the present month must show).
    - PREVIOUS sessions are frozen historical snapshots — hard-bounded at their
      end_date, so no current-year/future activity leaks into history.

    Returns {} when no session is selected."""
    from datetime import datetime as _dt, timedelta as _td
    ay = request_session(request)
    if not ay:
        return {}
    start, end = session_date_bounds(ay)
    if not start:
        return {}
    end_d = _dt.strptime(end, "%Y-%m-%d").date()
    today = _dt.now().date()
    # ONLY the actual current active session gets live-date extension.
    active = await db.sessions.find_one({"is_active": True}, {"_id": 0, "session_name": 1})
    if active and active.get("session_name") == ay and today > end_d:
        end_d = today
    end_excl = (end_d + _td(days=1)).isoformat()
    return {"created_at": {"$gte": start, "$lt": end_excl}}


# ─── Academic utilities ────────────────────────────────────────────────────────

def calculate_grade(percentage: float) -> str:
    """CBSE grading scale."""
    if percentage >= 91: return "A1"
    if percentage >= 81: return "A2"
    if percentage >= 71: return "B1"
    if percentage >= 61: return "B2"
    if percentage >= 51: return "C1"
    if percentage >= 41: return "C2"
    if percentage >= 33: return "D"
    return "E"


# ─── Atomic admission number generation ───────────────────────────────────────

ADMISSION_SERIAL_START = 101      # the first admission of every session is <YY>0101, e.g. 270101 for 2027-2028


async def generate_admission_number(session: str = None) -> str:
    """
    Generate a sequential, collision-free admission number for an academic session.
    Format: <last two digits of the session's start year><4-digit serial>, the serial starting at 0101.
    2027-2028 -> 270101, 270102, 270103 ...    2026-2027 -> 260101, 260102 ...

    `session` is the academic year the student is being admitted into (the admin-selected session). Numbers are sequential
    and unique within each session: one atomic counter per session start year. Students admitted earlier keep the numbers
    they already have (for example SFS2026/0003); if a number from this series already exists the counter moves past it,
    so a number is never issued twice.
    """
    m = _re.match(r"^(\d{4})-\d{4}$", session or "")
    year = int(m.group(1)) if m else datetime.now().year
    counter_key = f"admission_{year}"
    while True:
        # atomic: continue from the stored serial, but never below the first serial of the series
        counter = await db.counters.find_one_and_update(
            {"_id": counter_key},
            [{"$set": {"seq": {"$add": [{"$max": [{"$ifNull": ["$seq", 0]}, ADMISSION_SERIAL_START - 1]}, 1]}}}],
            upsert=True,
            return_document=True,
        )
        number = f"{year % 100:02d}{counter['seq']:04d}"
        if not await db.students.find_one({"admission_number": number}, {"_id": 1}):
            return number


# ─── Audit logging ─────────────────────────────────────────────────────────────

async def create_audit_log(
    entity_type: str,
    entity_id: str,
    action: str,
    changes: dict,
    user: dict
):
    """
    Write an immutable audit log entry.
    Never raises — failures are logged but do not break the main operation.
    """
    try:
        log = AuditLog(
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            changes=changes,
            performed_by=user["user_id"],
            performed_by_name=user.get("name", ""),
            performed_by_role=user.get("role"),
            academic_year=await active_session_name(),  # owning session
        )
        log_dict = log.model_dump()
        log_dict["created_at"] = log_dict["created_at"].isoformat()
        await db.audit_logs.insert_one(log_dict)
    except Exception as e:
        logger.error(f"Audit log write failed for {entity_type}/{entity_id}/{action}: {e}")


def get_rid(request: Request) -> str:
    """Return the request correlation ID attached by the middleware, or '-' if absent."""
    return getattr(request.state, "request_id", "-")


async def get_teacher_assigned_classes(user_id: str) -> list:
    """
    Return [{class_name, section}] for a teacher based on class_structures assignment.
    Returns empty list if no assignment found (caller should fall back to permissive mode).
    """
    employee = await db.employees.find_one(
        {"user_id": user_id, "is_active": True},
        {"_id": 0, "employee_id": 1}
    )
    if not employee:
        return []
    emp_id = employee["employee_id"]
    classes = await db.class_structures.find(
        {"is_active": True},
        {"_id": 0, "name": 1, "sections": 1}
    ).to_list(100)
    assigned = []
    for cls in classes:
        for sec in cls.get("sections", []):
            if sec.get("class_teacher_id") == emp_id:
                assigned.append({"class_name": cls["name"], "section": sec["section_name"]})
    return assigned


# ── Teacher access to students: only their own classes, and no finance data ────────────────────────────────────────

# Roles that may see a student's fee information (finance staff; a student/parent only ever gets their own record).
FEE_VISIBLE_ROLES = ("admin", "accountant", "student", "parent")
# Fee / discount related fields on a student record, and the admin-only app-login switch.
STUDENT_FEE_FIELDS = ("fee_status", "is_sibling", "sibling_student_id", "fee_discounts", "monthly_discount")
STUDENT_ADMIN_ONLY_FIELDS = ("web_login_enabled", "app_locked")


def can_see_student_fees(user: dict) -> bool:
    return (user or {}).get("role") in FEE_VISIBLE_ROLES


def strip_student_private_fields(doc: dict, user: dict) -> dict:
    """Remove the fields a role may not see from one student record (teachers: fee data and app-login switches)."""
    if doc is None or can_see_student_fees(user):
        return doc
    for f in STUDENT_FEE_FIELDS + STUDENT_ADMIN_ONLY_FIELDS:
        doc.pop(f, None)
    return doc


async def teacher_student_scope(user_id: str) -> list:
    """
    Mongo conditions (to be OR-ed) selecting the students a TEACHER may see:
      1. every class-section the teacher is class teacher of (Classes page assignment), and
      2. for teachers with no formal assignment, the class-sections where they have marked attendance.
    An empty list means the teacher has no classes, so they see no students at all (it used to mean "everyone").
    For 11th/12th the section IS the stream, so a student also matches on their stream (case-insensitive).
    """
    pairs = {(a["class_name"], a["section"]) for a in await get_teacher_assigned_classes(user_id)}
    if not pairs:
        rows = await db.attendance.aggregate([
            {"$match": {"marked_by": user_id, "entity_type": "student", "class_name": {"$ne": None}, "section": {"$ne": None}}},
            {"$group": {"_id": {"c": "$class_name", "s": "$section"}}},
        ]).to_list(200)
        pairs = {(r["_id"]["c"], r["_id"]["s"]) for r in rows}
    return [
        {"class_name": c, "$or": [{"section": s}, {"stream": {"$regex": f"^{_re.escape(str(s))}$", "$options": "i"}}]}
        for c, s in sorted(pairs)
    ]


async def teacher_can_see_student(user_id: str, student: dict) -> bool:
    """True when `student` belongs to one of the teacher's class-sections."""
    for cond in await teacher_student_scope(user_id):
        if student.get("class_name") != cond["class_name"]:
            continue
        for alt in cond["$or"]:
            if "section" in alt and student.get("section") == alt["section"]:
                return True
            rx = alt.get("stream", {}).get("$regex") if "stream" in alt else None
            if rx and student.get("stream") and re.fullmatch(rx, str(student["stream"]), re.IGNORECASE):
                return True
    return False
