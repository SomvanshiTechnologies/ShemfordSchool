"""OTP login for students. (Admin, accountant, teacher, parent and other roles keep their existing login, unchanged.)

Flow
  POST /auth/otp/request   {phone}                    -> {challenge_id, ...}   (same answer whether or not the number is known)
  POST /auth/otp/verify    {challenge_id, otp}        -> tokens, or the list of accounts that use the number
  POST /auth/otp/select    {challenge_id, user_id}    -> tokens (only after verify, only for an account on that number)
  POST /auth/otp/resend    {challenge_id}             -> a fresh code, subject to the cooldown and limits
  GET  /auth/otp/config                               -> whether OTP login is available (SMS configured)

The OTP proves who holds the phone. When one number belongs to several student accounts (siblings) the
user picks the account only AFTER the code is verified; the choice is restricted to the accounts matched at request time.
Tokens are issued by the same code path as password login (`_complete_login`), so role permissions, the app-only
restriction, deactivated / deletion-pending handling, token rotation, expiry and logout are all unchanged.
"""
import hashlib
import hmac
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException, Request

import sms_sender
from auth_utils import create_audit_log, JWT_SECRET
from database import db
from routes.auth import router, _complete_login

logger = logging.getLogger("shemford.otp")


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


OTP_LENGTH = _int_env("OTP_LENGTH", 6)
OTP_TTL_SECONDS = _int_env("OTP_TTL_SECONDS", 300)
OTP_MAX_ATTEMPTS = _int_env("OTP_MAX_ATTEMPTS", 5)
OTP_RESEND_COOLDOWN = _int_env("OTP_RESEND_COOLDOWN_SECONDS", 30)
OTP_MAX_RESENDS = _int_env("OTP_MAX_RESENDS", 3)
OTP_MAX_PER_PHONE_HOUR = _int_env("OTP_MAX_PER_PHONE_HOUR", 5)
OTP_MAX_PER_IP_HOUR = _int_env("OTP_MAX_PER_IP_HOUR", 20)
OTP_SELECT_WINDOW_SECONDS = _int_env("OTP_SELECT_WINDOW_SECONDS", 300)
_SECRET = (os.environ.get("OTP_SECRET") or JWT_SECRET).encode()

GENERIC_SENT = "If this number is registered, a code has been sent."
INVALID = "That code is invalid or has expired. Request a new one."


# ── helpers ───────────────────────────────────────────────────────────────────────────────────────

def normalize_phone(raw: Optional[str]) -> Optional[str]:
    """Digits only, last 10 (Indian mobile numbers; a +91 / 0 prefix is dropped). None if it is not a usable number."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) < 10:
        return None
    return digits[-10:]


def _hash_otp(challenge_id: str, otp: str) -> str:
    return hmac.new(_SECRET, f"{challenge_id}:{otp}".encode(), hashlib.sha256).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _parse(v) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    try:
        d = datetime.fromisoformat(str(v))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    return (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "unknown"))


def _phone_regex(phone10: str) -> dict:
    """Matches the stored number however it was typed (spaces, dashes, +91, leading 0)."""
    return {"$regex": r"\D*".join(phone10) + r"\D*$"}


async def accounts_for_phone(phone10: str) -> list:
    """Student login accounts reachable with this number.

    OTP login is for students only (admin, accountant, teacher, parent and other roles keep their existing login).
    A student is reached through their own number on the student record; a student with no number of their own is
    reached through the primary contact number on their record (the parent's). When several students share a number
    (siblings) every one of them is returned, and the user picks the account after verifying the code."""
    rx = _phone_regex(phone10)
    ids = []
    async for s in db.students.find({"phone": rx}, {"_id": 0, "user_id": 1}):
        if s.get("user_id"):
            ids.append(s["user_id"])
    async for s in db.students.find({"$or": [{"phone": None}, {"phone": ""}], "parent_phone": rx}, {"_id": 0, "user_id": 1}):
        if s.get("user_id"):
            ids.append(s["user_id"])
    seen, out = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    if not out:
        return out
    found = await db.users.find({"user_id": {"$in": out}, "role": "student"}, {"_id": 0, "user_id": 1}).to_list(len(out))
    ok = {u["user_id"] for u in found}
    return [i for i in out if i in ok]


async def _describe_accounts(user_ids: list) -> list:
    users = await db.users.find({"user_id": {"$in": user_ids}}, {"_id": 0}).to_list(len(user_ids))
    out = []
    for u in users:
        detail = ""
        if u.get("role") == "student":
            st = await db.students.find_one({"user_id": u["user_id"]}, {"_id": 0, "class_name": 1, "section": 1, "admission_number": 1},
                                            sort=[("created_at", -1)])
            if st:
                detail = f"Class {st.get('class_name', '')}{(' ' + st['section']) if st.get('section') else ''} · {st.get('admission_number', '')}"
        out.append({"user_id": u["user_id"], "name": u.get("name") or u.get("email", ""), "role": u.get("role"), "detail": detail})
    out.sort(key=lambda a: (a["role"] or "", a["name"]))
    return out


async def _check_send_limits(phone10: str, ip: str):
    """Per-number and per-IP hourly caps. Counted on every request (known number or not), so the limit itself never
    reveals whether a number is registered."""
    since = _iso(_now() - timedelta(hours=1))
    if await db.otp_send_log.count_documents({"phone": phone10, "at": {"$gte": since}}) >= OTP_MAX_PER_PHONE_HOUR:
        raise HTTPException(status_code=429, detail="Too many code requests for this number. Please try again later.")
    if await db.otp_send_log.count_documents({"ip": ip, "at": {"$gte": since}}) >= OTP_MAX_PER_IP_HOUR:
        raise HTTPException(status_code=429, detail="Too many code requests. Please try again later.")


async def _log_send(phone10: str, ip: str):
    await db.otp_send_log.insert_one({"phone": phone10, "ip": ip, "at": _iso(_now()),
                                      "expires_at": _now() + timedelta(hours=2)})


async def _issue_code(ch: dict, phone10: str, send: bool) -> dict:
    """New code for a challenge: store only its hash, deliver it when the number has accounts."""
    otp = "".join(secrets.choice("0123456789") for _ in range(OTP_LENGTH))
    now = _now()
    upd = {"otp_hash": _hash_otp(ch["challenge_id"], otp), "expires_at": _iso(now + timedelta(seconds=OTP_TTL_SECONDS)),
           "last_sent_at": _iso(now), "attempts": 0}
    await db.otp_challenges.update_one({"challenge_id": ch["challenge_id"]}, {"$set": upd})
    if send and ch.get("user_ids"):
        await sms_sender.send_otp_sms(phone10, otp, max(1, OTP_TTL_SECONDS // 60))
    return upd


def _public(ch_id: str, phone10: str) -> dict:
    return {"message": GENERIC_SENT, "challenge_id": ch_id, "masked_phone": "******" + phone10[-4:],
            "expires_in": OTP_TTL_SECONDS, "resend_after": OTP_RESEND_COOLDOWN, "otp_length": OTP_LENGTH}


# ── routes ────────────────────────────────────────────────────────────────────────────────────────

@router.get("/auth/otp/config")
async def otp_config():
    return {"enabled": sms_sender.otp_login_available(), "student_password_login_enabled": sms_sender.password_login_enabled(),
            "otp_length": OTP_LENGTH,
            "resend_after": OTP_RESEND_COOLDOWN, "expires_in": OTP_TTL_SECONDS}


@router.get("/auth/otp/shared-numbers")
async def otp_shared_numbers(request: Request):
    """Admin data check: login numbers used by more than one active student account (siblings sharing a parent's number).
    The younger child should be given a secondary number (their own phone on the student record) so each OTP reaches one
    account; until then the user is asked which account to open after verifying the code."""
    from auth_utils import require_roles
    from models import UserRole
    await require_roles(UserRole.ADMIN)(request)
    groups: dict = {}
    async for st in db.students.find({"is_active": True, "user_id": {"$nin": [None, ""]}},
                                     {"_id": 0, "student_id": 1, "first_name": 1, "last_name": 1, "class_name": 1, "section": 1,
                                      "admission_number": 1, "phone": 1, "parent_phone": 1, "mother_phone": 1, "date_of_birth": 1}):
        number = normalize_phone(st.get("phone")) or normalize_phone(st.get("parent_phone"))
        if number:
            groups.setdefault(number, []).append({
                "student_id": st["student_id"], "name": f"{st.get('first_name', '')} {st.get('last_name', '')}".strip(),
                "class": f"{st.get('class_name', '')} {st.get('section', '')}".strip(), "admission_number": st.get("admission_number"),
                "date_of_birth": st.get("date_of_birth"), "secondary_number_on_record": normalize_phone(st.get("mother_phone"))})
    out = [{"number": "******" + n[-4:], "students": sorted(v, key=lambda x: x.get("date_of_birth") or "")}
           for n, v in groups.items() if len(v) > 1]
    return {"shared_numbers": len(out), "groups": out}


@router.post("/auth/otp/request")
async def otp_request(request: Request):
    if not sms_sender.otp_login_available():
        raise HTTPException(status_code=503, detail="OTP login is not available right now. Please use your password.")
    body = await request.json()
    phone10 = normalize_phone(body.get("phone"))
    if not phone10:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number.")
    ip = _client_ip(request)
    await _check_send_limits(phone10, ip)

    # cooldown: an open challenge for this number that was sent a moment ago
    recent = await db.otp_challenges.find_one(
        {"phone": phone10, "used": False, "last_sent_at": {"$gte": _iso(_now() - timedelta(seconds=OTP_RESEND_COOLDOWN))}},
        {"_id": 0, "challenge_id": 1, "last_sent_at": 1})
    if recent:
        raise HTTPException(status_code=429, detail=f"Please wait {OTP_RESEND_COOLDOWN} seconds before asking for another code.")

    user_ids = await accounts_for_phone(phone10)
    ch = {"challenge_id": secrets.token_urlsafe(24), "phone": phone10, "user_ids": user_ids, "used": False, "verified": False,
          "verified_at": None, "attempts": 0, "resends": 0, "otp_hash": "", "created_ip": ip,
          "created_at": _iso(_now()), "last_sent_at": _iso(_now()), "expires_at": _iso(_now()),
          "purge_at": _now() + timedelta(hours=24)}
    await db.otp_challenges.insert_one(dict(ch))
    await _log_send(phone10, ip)
    await _issue_code(ch, phone10, send=True)
    return _public(ch["challenge_id"], phone10)


async def _open_challenge(challenge_id: Optional[str]) -> dict:
    ch = await db.otp_challenges.find_one({"challenge_id": challenge_id or ""}, {"_id": 0})
    if not ch or ch.get("used"):
        raise HTTPException(status_code=400, detail=INVALID)
    return ch


@router.post("/auth/otp/verify")
async def otp_verify(request: Request):
    body = await request.json()
    ch = await _open_challenge(body.get("challenge_id"))
    otp = re.sub(r"\D", "", str(body.get("otp") or ""))
    exp = _parse(ch.get("expires_at"))
    if ch.get("verified") or not exp or exp < _now() or ch.get("attempts", 0) >= OTP_MAX_ATTEMPTS:
        raise HTTPException(status_code=400, detail=INVALID)

    # Count the attempt before comparing, so parallel guesses cannot beat the limit.
    updated = await db.otp_challenges.find_one_and_update(
        {"challenge_id": ch["challenge_id"], "attempts": {"$lt": OTP_MAX_ATTEMPTS}}, {"$inc": {"attempts": 1}},
        projection={"_id": 0, "otp_hash": 1})
    if not updated or not otp or not hmac.compare_digest(updated.get("otp_hash", ""), _hash_otp(ch["challenge_id"], otp)):
        raise HTTPException(status_code=400, detail=INVALID)
    if not ch.get("user_ids"):
        raise HTTPException(status_code=400, detail=INVALID)

    # The code is right. Mark it spent so it can never be replayed.
    claimed = await db.otp_challenges.update_one(
        {"challenge_id": ch["challenge_id"], "verified": False, "used": False},
        {"$set": {"verified": True, "verified_at": _iso(_now()), "otp_hash": ""}})
    if claimed.modified_count != 1:
        raise HTTPException(status_code=400, detail=INVALID)

    users = await db.users.find({"user_id": {"$in": ch["user_ids"]}}, {"_id": 0}).to_list(50)
    active = [u for u in users if u.get("is_active", True)]
    platform = body.get("platform")
    if len(active) == 1 or (not active and len(users) == 1):
        return await _finish(ch, (active or users)[0], platform)
    if not active:
        # every account on this number is deactivated: surface the normal account-status answer
        return await _finish(ch, users[0], platform)
    return {"requires_account_selection": True, "challenge_id": ch["challenge_id"],
            "accounts": await _describe_accounts([u["user_id"] for u in active]),
            "select_within": OTP_SELECT_WINDOW_SECONDS}


async def _finish(ch: dict, user: dict, platform: Optional[str]) -> dict:
    result = await _complete_login(user, platform)
    await db.otp_challenges.update_one({"challenge_id": ch["challenge_id"]}, {"$set": {"used": True, "used_at": _iso(_now()),
                                                                                       "login_user_id": user["user_id"]}})
    await create_audit_log("user", user["user_id"], "otp_login", {"method": "otp", "phone": "******" + ch["phone"][-4:]},
                           {"user_id": user["user_id"], "name": user.get("name", "")})
    return result


@router.post("/auth/otp/select")
async def otp_select(request: Request):
    body = await request.json()
    ch = await _open_challenge(body.get("challenge_id"))
    verified_at = _parse(ch.get("verified_at"))
    if (not ch.get("verified") or not verified_at
            or verified_at < _now() - timedelta(seconds=OTP_SELECT_WINDOW_SECONDS)):
        raise HTTPException(status_code=400, detail=INVALID)
    user_id = body.get("user_id")
    if user_id not in (ch.get("user_ids") or []):
        raise HTTPException(status_code=400, detail=INVALID)
    user = await db.users.find_one({"user_id": user_id}, {"_id": 0})
    if not user:
        raise HTTPException(status_code=400, detail=INVALID)
    return await _finish(ch, user, body.get("platform"))


@router.post("/auth/otp/resend")
async def otp_resend(request: Request):
    if not sms_sender.otp_login_available():
        raise HTTPException(status_code=503, detail="OTP login is not available right now. Please use your password.")
    body = await request.json()
    ch = await _open_challenge(body.get("challenge_id"))
    if ch.get("verified"):
        raise HTTPException(status_code=400, detail=INVALID)
    ip = _client_ip(request)
    last = _parse(ch.get("last_sent_at"))
    if last and (_now() - last).total_seconds() < OTP_RESEND_COOLDOWN:
        wait = int(OTP_RESEND_COOLDOWN - (_now() - last).total_seconds()) + 1
        raise HTTPException(status_code=429, detail=f"Please wait {wait} seconds before asking for another code.")
    if ch.get("resends", 0) >= OTP_MAX_RESENDS:
        raise HTTPException(status_code=429, detail="No more resends for this request. Start again to get a new code.")
    await _check_send_limits(ch["phone"], ip)
    await db.otp_challenges.update_one({"challenge_id": ch["challenge_id"]}, {"$inc": {"resends": 1}})
    await _log_send(ch["phone"], ip)
    await _issue_code(ch, ch["phone"], send=True)
    return _public(ch["challenge_id"], ch["phone"])
