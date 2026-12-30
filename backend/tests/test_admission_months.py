"""Monthly fees chosen at admission: which months can be ticked, validation, and the breakdown rows."""
import os
import sys

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_db")

from routes import fees  # noqa: E402

CFG = {"admission_fee": 2500, "registration_fee": 500, "monthly_tuition": 1350, "e_learning_fee": 150,
       "sibling_tuition_discount_amount": 200}


def test_admission_month_is_the_session_first_month_for_a_future_session():
    # admitting in Dec 2026 into 2027-2028: that month is not in the session, so billing starts in April 2027
    assert fees.admission_month_of("2027-2028", "2026-12-30") == "2027-04"
    assert fees.admission_month_of("2026-2027", "2026-12-30") == "2026-12"


def test_every_month_of_the_session_can_be_ticked_and_earlier_ones_are_marked():
    opts = fees.admission_month_options("2026-2027", "2026-12-30")
    assert [m["value"] for m in opts["months"]][0] == "2026-04" and len(opts["months"]) == 12
    assert opts["default"] == ["2026-12"]
    early = [m["value"] for m in opts["months"] if m["before_admission"]]
    assert early == ["2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]


def test_selected_months_are_validated_and_sorted():
    assert fees.clean_selected_months("2026-2027", ["2026-06", "2026-04"], "2026-12-30") == ["2026-04", "2026-06"]
    assert fees.clean_selected_months("2026-2027", None, "2026-12-30") == ["2026-12"]       # nothing said: first month
    assert fees.clean_selected_months("2026-2027", "none", "2026-12-30") == []               # ticked nothing
    with pytest.raises(HTTPException):
        fees.clean_selected_months("2026-2027", ["2027-04"], "2026-12-30")


def test_breakdown_has_one_pair_of_rows_per_ticked_month():
    rows = fees.build_admission_fee_breakdown(CFG, False, ["2026-10", "2026-11", "2026-12"])
    monthly = [r for r in rows if r["fee_type"] == "monthly"]
    assert [r["label"] for r in monthly] == ["Tuition — Oct 2026", "E-Learning — Oct 2026", "Tuition — Nov 2026",
                                             "E-Learning — Nov 2026", "Tuition — Dec 2026", "E-Learning — Dec 2026"]
    assert sum(r["net_amount"] for r in monthly) == 3 * 1500


def test_breakdown_without_a_choice_keeps_the_first_month_rows_and_none_means_no_monthly_rows():
    assert [r["label"] for r in fees.build_admission_fee_breakdown(CFG, False) if r["fee_type"] == "monthly"] == \
        ["Tuition (1st Month)", "E-Learning (1st Month)"]
    assert [r for r in fees.build_admission_fee_breakdown(CFG, False, []) if r["fee_type"] == "monthly"] == []


def test_sibling_tuition_discount_applies_to_every_ticked_month():
    rows = fees.build_admission_fee_breakdown(CFG, True, ["2026-11", "2026-12"])
    tuition = [r for r in rows if r["fee_component"] == "tuition"]
    assert [r["net_amount"] for r in tuition] == [1150, 1150]
