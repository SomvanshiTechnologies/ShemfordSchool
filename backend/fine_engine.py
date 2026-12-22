"""Daily fine on overdue tuition, set per class in Fee Configuration (its Late Fee amount is charged per day).

Rules confirmed by the school:
  * fee head: tuition only
  * one rate for the whole institution (kept identical on every fee configuration)
  * Rs.<amount> for every day after the due date: 11th = 1 day, 12th = 2 days ... Sundays and holidays do not count
  * no maximum: the fine keeps growing until the fee is paid in full (monthly fees cannot be part-paid)
  * fees already overdue when the fine is switched on are fined from their own due date
  * grace_days does not delay the fine (it only affects when a fee is labelled overdue)
  * recalculated from the rules every time, so adding a holiday later lowers the fine; nothing is ever added twice
  * the fine stays on its original fee entry (and so its academic year)
  * only an admin can set the amount or waive a fine

The fine is written into the existing ledger fields (late_fee_applied / net_amount / remaining_balance), so receipts,
reports and balances keep working unchanged. A fine stops growing as soon as the fee is settled (paid / waived).
"""
import asyncio
import logging
from datetime import datetime, date, timedelta, timezone
from typing import Optional

from database import db

logger = logging.getLogger("shemford.fine")

UNPAID = ["pending", "overdue", "partially_paid"]


def _parse(d: Optional[str]) -> Optional[date]:
    try:
        return datetime.strptime(str(d)[:10], "%Y-%m-%d").date() if d else None
    except ValueError:
        return None


def settings_from_config(cfg: Optional[dict]) -> dict:
    """Fine settings for one class, read from its fee configuration."""
    cfg = cfg or {}
    rate = float(cfg.get("late_fee") or 0)
    return {"enabled": bool(cfg.get("late_fee_enabled")) and rate > 0, "rate_per_day": rate,
            "go_live_date": cfg.get("fine_go_live_date")}


def fine_days(due: date, today: date, skip: Optional[set] = None) -> int:
    """Days that attract the fine: every day after the due date up to today, except Sundays and holidays."""
    skip = skip or set()
    n, d = 0, due + timedelta(days=1)
    while d <= today:
        if d.weekday() != 6 and d.isoformat() not in skip:
            n += 1
        d += timedelta(days=1)
    return n


def compute_fine(entry: dict, settings: dict, today: Optional[date] = None, holidays: Optional[set] = None) -> float:
    """Gross fine accrued so far for one ledger entry (before any waiver). `holidays` is a set of YYYY-MM-DD strings."""
    today = today or date.today()
    due = _parse(entry.get("due_date"))
    if not due or not settings.get("enabled"):
        return 0.0
    days = fine_days(due, today, holidays)
    if days <= 0:
        return 0.0
    return round(days * float(settings["rate_per_day"]), 2)   # no maximum: it grows each day until the fee is paid


async def _class_settings(student_id: str, cache: dict, database) -> dict:
    if student_id not in cache:
        from routes.fees import get_fee_config, current_academic_year
        st = await database.students.find_one({"student_id": student_id},
                                        {"_id": 0, "class_name": 1, "academic_year": 1, "stream": 1})
        cfg = await get_fee_config(st.get("class_name", ""), st.get("academic_year") or current_academic_year(),
                                   st.get("stream")) if st else None
        cache[student_id] = settings_from_config(cfg)
    return cache[student_id]


async def accrue_fines(query: Optional[dict] = None, today: Optional[date] = None, database=None) -> int:
    """Bring the fine up to date on unpaid tuition entries matching `query`. Returns how many entries changed."""
    database = database if database is not None else db
    today = today or date.today()
    q = {"status": {"$in": UNPAID}, "fee_component": "tuition", **(query or {})}
    cache: dict = {}
    holidays = {h["date"] async for h in database.holidays.find({"is_active": True}, {"_id": 0, "date": 1}) if h.get("date")}
    changed = 0
    async for e in database.student_ledger.find(q, {"_id": 0}):
        settings = await _class_settings(e["student_id"], cache, database)
        if not settings["enabled"]:
            continue
        # Entries carrying an old flat late fee (no daily fine record) are left exactly as they were.
        if "fine_accrued" not in e and float(e.get("late_fee_applied", 0) or 0) > 0:
            continue
        before = float(e.get("fine_accrued", 0) or 0)
        # Always recomputed from the rules (due date, Sundays, stored holidays, rate): the stored figure is a result, not
        # a running total, so re-running can never double-count, and a holiday added later lowers it.
        accrued = compute_fine(e, settings, today, holidays)
        if accrued == before and "fine_accrued" in e and not (accrued > 0 and e.get("status") == "pending"):
            continue
        waived = float(e.get("fine_waived", 0) or 0)
        fine = round(max(accrued - waived, 0), 2)
        net = round(float(e["gross_amount"]) - float(e.get("concession_amount", 0) or 0) + fine, 2)
        paid = float(e.get("amount_paid", 0) or 0)
        remaining = round(net - paid, 2)
        upd = {"fine_accrued": accrued, "fine_waived": waived, "late_fee_applied": fine,
               "net_amount": net, "remaining_balance": max(remaining, 0), "fine_updated_on": today.isoformat()}
        if accrued > 0 and e.get("status") == "pending":
            upd["status"] = "overdue"            # the fine starts on the 11th whatever grace_days says, so the fee is overdue too
        elif remaining <= 0.005 and paid > 0:
            upd["status"] = "paid"               # an older part-payment now covers the (reduced) total
        await database.student_ledger.update_one({"ledger_id": e["ledger_id"]}, {"$set": upd})
        changed += 1
    return changed


async def heal_remaining_balances(database=None) -> int:
    """remaining_balance on an open fee must equal net_amount - amount_paid. Concessions applied before this was kept in
    step (and imported rows) can leave it stale, which makes balance reports overstate what is owed. This is the same
    correction the app already makes whenever a student's ledger is opened, applied to everyone."""
    database = database if database is not None else db
    fixed = 0
    async for e in database.student_ledger.find(
            {"status": {"$in": UNPAID}},
            {"_id": 0, "ledger_id": 1, "net_amount": 1, "amount_paid": 1, "remaining_balance": 1}):
        correct = round(float(e.get("net_amount") or 0) - float(e.get("amount_paid") or 0), 2)
        if abs(float(e.get("remaining_balance") or 0) - correct) > 0.005:
            await database.student_ledger.update_one({"ledger_id": e["ledger_id"]}, {"$set": {"remaining_balance": correct}})
            fixed += 1
    return fixed


async def run_fine_scheduler(poll_seconds: int = 3600):
    """Hourly sweep so balances and reports are right even if nobody opens a student's ledger."""
    while True:
        try:
            healed = await heal_remaining_balances()
            if healed:
                logger.info("Corrected the balance on %d fee entries", healed)
            n = await accrue_fines()
            if n:
                logger.info("Daily fine updated on %d ledger entries", n)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # never let the loop die
            logger.warning("Daily fine sweep failed: %s", exc)
        await asyncio.sleep(poll_seconds)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
