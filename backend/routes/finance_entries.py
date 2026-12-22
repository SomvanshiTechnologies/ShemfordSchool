"""Income and expense entries, with the groups they belong to.

Confirmed defaults
  * Admin and Accountant can add income and expense entries; only Admin can cancel one, and only Admin manages groups.
  * An entry has a date, group, amount, payer/payee, payment mode, reference and remark. Entries are never deleted or
    edited: a mistake is cancelled with a reason (kept, shown only when asked for) and re-entered.
  * No bill attachments.
  * Fee collections feed Income automatically (group "Fees") and paid payroll feeds Expense automatically (group
    "Salaries"), so those two groups are system groups: nobody types entries into them (that would double count).
  * Accountant rule carried over from fee collection: an accountant cannot back-date; admin can. Nobody can future-date.
Reports (Income, Income Group, Expense, Expense Group, Income Expense Balance) read these entries; see fees_reports_extra.
"""
import re
import uuid
from datetime import date, datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Request

from auth_utils import create_audit_log, require_roles
from database import db
from models import UserRole

router = APIRouter()

KINDS = ("income", "expense")
PAYMENT_MODES = ["cash", "upi", "bank_transfer", "cheque", "card", "online", "other"]
SYSTEM_GROUPS = {"income": "Fees", "expense": "Salaries"}
DEFAULT_GROUPS = {
    "income": ["Fees", "Donations", "Rent", "Other"],
    "expense": ["Salaries", "Utilities", "Maintenance", "Stationery", "Events", "Other"],
}


def session_of(d: date) -> str:
    y = d.year if d.month >= 4 else d.year - 1
    return f"{y}-{y + 1}"


def _clean(v, n=200) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


async def ensure_default_groups():
    """First use only: seed the starting groups. They are ordinary rows afterwards (add more, disable, rename)."""
    for kind, names in DEFAULT_GROUPS.items():
        if await db.finance_groups.count_documents({"kind": kind}) > 0:
            continue
        for i, name in enumerate(names):
            await db.finance_groups.update_one(
                {"kind": kind, "name_key": name.lower()},
                {"$setOnInsert": {"group_id": f"fgrp_{uuid.uuid4().hex[:10]}", "kind": kind, "name": name, "name_key": name.lower(),
                                  "system": name == SYSTEM_GROUPS[kind], "active": True, "sort_order": i,
                                  "created_at": datetime.now(timezone.utc).isoformat()}},
                upsert=True)


def _kind(v) -> str:
    k = (v or "").strip().lower()
    if k not in KINDS:
        raise HTTPException(status_code=400, detail="kind must be income or expense")
    return k


@router.get("/finance/groups")
async def list_groups(request: Request, kind: Optional[str] = None, include_inactive: bool = False):
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    await ensure_default_groups()
    q: dict = {}
    if kind:
        q["kind"] = _kind(kind)
    if not include_inactive:
        q["active"] = True
    return await db.finance_groups.find(q, {"_id": 0}).sort([("kind", 1), ("sort_order", 1), ("name", 1)]).to_list(200)


@router.post("/finance/groups")
async def add_group(request: Request):
    user = await require_roles(UserRole.ADMIN)(request)
    await ensure_default_groups()
    body = await request.json()
    kind = _kind(body.get("kind"))
    name = _clean(body.get("name"), 60)
    if not name:
        raise HTTPException(status_code=400, detail="Enter a group name.")
    if await db.finance_groups.find_one({"kind": kind, "name_key": name.lower()}, {"_id": 1}):
        raise HTTPException(status_code=409, detail=f"A {kind} group called '{name}' already exists.")
    n = await db.finance_groups.count_documents({"kind": kind})
    doc = {"group_id": f"fgrp_{uuid.uuid4().hex[:10]}", "kind": kind, "name": name, "name_key": name.lower(), "system": False,
           "active": True, "sort_order": n, "created_at": datetime.now(timezone.utc).isoformat()}
    await db.finance_groups.insert_one(dict(doc))
    await create_audit_log("finance_group", doc["group_id"], "create", {"kind": kind, "name": name}, user)
    return doc


@router.put("/finance/groups/{group_id}")
async def update_group(group_id: str, request: Request):
    """Disable / enable a group. Disabling only hides it from new entries; existing entries keep it."""
    user = await require_roles(UserRole.ADMIN)(request)
    body = await request.json()
    g = await db.finance_groups.find_one({"group_id": group_id}, {"_id": 0})
    if not g:
        raise HTTPException(status_code=404, detail="Group not found")
    if g.get("system") and body.get("active") is False:
        raise HTTPException(status_code=400, detail=f"'{g['name']}' is fed automatically and cannot be disabled.")
    upd = {}
    if "active" in body:
        upd["active"] = bool(body["active"])
    if not upd:
        raise HTTPException(status_code=400, detail="Nothing to update.")
    await db.finance_groups.update_one({"group_id": group_id}, {"$set": upd})
    await create_audit_log("finance_group", group_id, "update", upd, user)
    return await db.finance_groups.find_one({"group_id": group_id}, {"_id": 0})


@router.post("/finance/entries")
async def add_entry(request: Request):
    user = await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    await ensure_default_groups()
    body = await request.json()
    kind = _kind(body.get("kind"))
    group = await db.finance_groups.find_one({"group_id": body.get("group_id"), "kind": kind}, {"_id": 0})
    if not group:
        raise HTTPException(status_code=400, detail="Choose a group.")
    if not group.get("active", True):
        raise HTTPException(status_code=400, detail=f"The group '{group['name']}' is disabled.")
    if group.get("system"):
        raise HTTPException(status_code=400, detail=f"'{group['name']}' is filled in automatically from "
                            f"{'fee collections' if kind == 'income' else 'paid payroll'}; choose another group.")
    try:
        amount = round(float(body.get("amount")), 2)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Enter the amount as a number.")
    if not (0 < amount <= 100000000):
        raise HTTPException(status_code=400, detail="The amount must be more than 0.")
    try:
        d = datetime.strptime(_clean(body.get("date"), 10) or date.today().isoformat(), "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Enter a valid date.")
    today = date.today()
    if d > today:
        raise HTTPException(status_code=400, detail="The date cannot be in the future.")
    if user["role"] == UserRole.ACCOUNTANT and d != today:
        raise HTTPException(status_code=403, detail="An accountant can only record entries dated today. Ask an admin to back-date.")
    mode = _clean(body.get("payment_mode"), 20).lower() or "cash"
    if mode not in PAYMENT_MODES:
        raise HTTPException(status_code=400, detail="Choose a valid payment mode.")
    party = _clean(body.get("party"), 100)
    if kind == "expense" and not party:
        raise HTTPException(status_code=400, detail="Enter who was paid.")
    doc = {
        "entry_id": f"fe_{uuid.uuid4().hex[:12]}", "kind": kind, "group_id": group["group_id"], "group_name": group["name"],
        "date": d.isoformat(), "amount": amount, "party": party, "payment_mode": mode, "reference": _clean(body.get("reference"), 60),
        "remark": _clean(body.get("remark"), 300), "academic_year": session_of(d), "status": "active",
        "created_by": user.get("user_id"), "created_by_name": user.get("name") or user.get("email"),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await db.finance_entries.insert_one(dict(doc))
    await create_audit_log("finance_entry", doc["entry_id"], "create", {k: doc[k] for k in ("kind", "group_name", "date", "amount", "party")}, user)
    return doc


@router.get("/finance/entries")
async def list_entries(request: Request, kind: Optional[str] = None, status: str = "active"):
    await require_roles(UserRole.ADMIN, UserRole.ACCOUNTANT)(request)
    q: dict = {}
    if kind:
        q["kind"] = _kind(kind)
    if status in ("active", "cancelled"):
        q["status"] = status
    return await db.finance_entries.find(q, {"_id": 0}).sort([("date", -1), ("created_at", -1)]).to_list(2000)


@router.post("/finance/entries/{entry_id}/cancel")
async def cancel_entry(entry_id: str, request: Request):
    user = await require_roles(UserRole.ADMIN)(request)
    body = await request.json()
    reason = _clean(body.get("reason"), 300)
    if not reason:
        raise HTTPException(status_code=400, detail="Enter the reason for cancelling this entry.")
    e = await db.finance_entries.find_one({"entry_id": entry_id}, {"_id": 0})
    if not e:
        raise HTTPException(status_code=404, detail="Entry not found")
    if e.get("status") != "active":
        raise HTTPException(status_code=400, detail="This entry is already cancelled.")
    await db.finance_entries.update_one({"entry_id": entry_id}, {"$set": {
        "status": "cancelled", "cancel_reason": reason, "cancelled_by": user.get("user_id"),
        "cancelled_at": datetime.now(timezone.utc).isoformat()}})
    await create_audit_log("finance_entry", entry_id, "cancel", {"reason": reason, "amount": e["amount"], "group": e["group_name"]}, user)
    return {"message": "Entry cancelled. It no longer counts in any report."}
