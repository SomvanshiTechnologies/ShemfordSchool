"""One-off clean-up for QA-007: older payroll rows still hold the employee's FULL bank account number.

Payroll now stores only the last four digits (`bank_account_last4`); the full number stays encrypted on the employee record.
This script converts the existing rows: it keeps the last four digits and removes the full number from the payroll document.
Nothing else on the row (amounts, status, dates, IFSC, bank name) is changed, and the employee records are not touched.

  python mask_payroll_bank_numbers.py            # DRY RUN - only reports what it would change
  python mask_payroll_bank_numbers.py --apply    # does it

Uses MONGO_URL / DB_NAME from the environment (or backend/.env). Run the dry run first and check the count.
"""
import argparse
import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient

from security import mask_account_number


async def main(apply: bool):
    load_dotenv(Path(__file__).parent / ".env")
    client = AsyncIOMotorClient(os.environ["MONGO_URL"])
    db = client[os.environ["DB_NAME"]]
    q = {"bank_account_number": {"$nin": [None, ""]}}
    total = await db.payroll.count_documents(q)
    print(f"database {os.environ['DB_NAME']}: {total} payroll row(s) still hold a full account number")
    changed = 0
    async for r in db.payroll.find(q, {"payroll_id": 1, "bank_account_number": 1}):
        last4 = mask_account_number(r["bank_account_number"])[-4:]
        if apply:
            await db.payroll.update_one({"payroll_id": r["payroll_id"]},
                                        {"$set": {"bank_account_last4": last4 or None}, "$unset": {"bank_account_number": ""}})
        changed += 1
    print(("masked " if apply else "would mask ") + f"{changed} row(s)" + ("" if apply else "  (dry run - nothing was changed; add --apply)"))
    client.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    asyncio.run(main(ap.parse_args().apply))
