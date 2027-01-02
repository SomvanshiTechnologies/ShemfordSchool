"""One-off clean-up: the Expense reports were removed, so delete the expense entries and expense groups they used.

Only kind="expense" rows of `finance_entries` and `finance_groups` are deleted. Income entries/groups, payroll, fee records and
the audit log are not touched.

  python remove_expense_data.py            # DRY RUN - only counts what it would delete
  python remove_expense_data.py --apply    # deletes them (cannot be undone)

Uses MONGO_URL / DB_NAME from the environment (or backend/.env).
"""
import argparse
import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient


async def main(apply: bool):
    load_dotenv(Path(__file__).parent / ".env")
    db = AsyncIOMotorClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
    q = {"kind": "expense"}
    n_entries = await db.finance_entries.count_documents(q)
    n_groups = await db.finance_groups.count_documents(q)
    print(f"database {os.environ['DB_NAME']}: {n_entries} expense entr{'y' if n_entries == 1 else 'ies'}, {n_groups} expense group(s)")
    if apply:
        r1 = await db.finance_entries.delete_many(q)
        r2 = await db.finance_groups.delete_many(q)
        print(f"deleted {r1.deleted_count} entries and {r2.deleted_count} groups")
    else:
        print("dry run - nothing was deleted; add --apply to delete")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    asyncio.run(main(ap.parse_args().apply))
