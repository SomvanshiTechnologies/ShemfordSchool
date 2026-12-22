# Fees, Receipts and Accountant Role: Changes for the Mobile App Developer

**Audience:** whoever maintains the mobile app (the native app under `mobile/` and the mobile web screens under `frontend/src/mobile/`).
**Scope of this release:** web application and backend only. **Nothing in the mobile folders was changed.** The mobile app talks to the same API, so several backend changes reach it automatically. This document lists what changes for it, what it should check, and what is web-only for now.

All changes are in `backend/routes/*.py` and the web screens `frontend/src/components/*`. There are **no removed or renamed API fields**; new fields are additive. The behaviour changes that could surprise an app are in sections 1, 2 and 5.

---

## 1. Fee list order (applies to the mobile app automatically)

`GET /api/fees/ledger/{student_id}` (and its alias `GET /api/fees/student/{student_id}`) returns the fee list grouped as `ledger.one_time`, `ledger.yearly` and `ledger.monthly`. **Each group is now returned already sorted**:

1. **Unpaid fees first**: every status that still has money to collect: `pending`, `overdue`, `partially_paid`.
2. **Settled fees last**: `paid` and `waived`.
3. Each section is **chronological by due date**. Fees with the same due date follow a fixed order: registration, admission, caution deposit, annual, activity, exam, lab, AI & robotics, tuition, e-learning, upgradation.

What the app should do:
- **Render each group in the order received. Do not re-sort** by status, name or amount, or you will undo this.
- After a payment, re-fetch the ledger. The fee that just became fully paid moves to the bottom on that next load. Nothing else is needed.
- The same response is used for admin, accountant, student and parent logins, so all four see the same order.

Things that did **not** change: field names, the `summary` block, `payments` (Payment History order), and payment allocation (`POST /fees/pay` still pays the oldest due first by its own query).

**Status quirk, not new:** a fee that is past its due date and partly paid keeps the status `overdue` (with `amount_paid` set and `remaining_balance` showing what is left). It is **not** switched to `partially_paid`. Treat any entry with `remaining_balance > 0` as unpaid.

### Totals fix: `summary.total_pending` and `summary.total_overdue`
Previously a partly paid entry that was also overdue was counted at its **full** amount. Example: Admission Fee ₹2,500 with ₹650 paid made `total_pending` ₹650 too high. Both totals now count **only the remaining balance**. If the app recomputes totals itself from the ledger, use `remaining_balance` (when greater than 0), not `net_amount`, for unpaid entries.

---

## 2. Receipts

### 2.1 `GET /api/fees/receipt/{payment_id}/pdf`: layout changed
- **One copy per A4 portrait page.** The PDF now has **2 pages**: page 1 is the Office Copy, page 2 is the Student Copy. Before, both copies sat side by side on one page, at about half the text size (text is now roughly 1.5 to 1.8 times larger).
- **Every fee head is listed.** The old "+ N more fee line(s)" summary row only appears above about 40 rows.
- **Rows are in due-date order** (same order rule as section 1). Display only.
- **Split payments** print the per-mode amounts under the payment mode, for example `Cash ₹10,000.00 + Online ₹9,600.00 = Total ₹19,600.00`.
- Long fee names shrink to fit their column instead of being cut off.
- Same URL, same `Content-Disposition` filename (`FeesReceipt_<StudentName>.pdf`), same auth. The optional `?ledger_id=` still scopes the receipt to **one fee** (kept as is).

What the app should check: the in-app PDF viewer or share/print flow must handle a **2-page** document. Anything that assumed a single page (for example a thumbnail of page 1 only, or a fixed print range) should be reviewed.

### 2.2 `GET /api/fees/receipt/{payment_id}/details`: one new field
```json
{
  "payment_mode": "Split",
  "split_breakdown": [ {"mode": "Cash", "amount": 10000.0}, {"mode": "Online", "amount": 9600.0} ],
  "items": [ ... ],
  "paid": 19600.0
}
```
- `split_breakdown` is `[]` for every non-split payment. For a split it lists each mode with a positive amount, and the amounts add up to `paid`. `payment_mode` is still the plain label (`"Split"`).
- `items` are now in due-date order.
- All other fields are unchanged.

### 2.3 Which receipt a button should open (unchanged, stated for clarity)
- The PDF button next to **one paid fee** should call the PDF endpoint **with** `?ledger_id=<that fee>`: it shows that fee only.
- **Payment History** should call it **without** `ledger_id`: it shows the complete receipt for the transaction, covering every fee paid together.

---

## 3. New fee component: E-Learning

E-Learning is a separate **monthly** fee that sits beside tuition.

| Where | Value |
|---|---|
| Fee configuration field (`/fees/components`) | `e_learning_fee` (number, default 0) |
| Ledger `fee_component` | `e_learning`, `fee_type: "monthly"`, one entry per month, description like `E-Learning — Dec 2026` |
| Receipt / report label | `E-Learning Fee` |
| Report filter value | `e_learning` |

What the app should check:
- Anything that maps `fee_component` to a label, icon or colour needs an `e_learning` entry, or it will fall back to a generic label.
- Monthly lists now contain **two entries per month** (tuition and e-learning) for classes that have an E-Learning fee. Code that assumed one monthly entry per month, for example a "12 instalments" counter, should be reviewed. The backend's `summary.months_paid` / `months_pending` still count **tuition only**.
- No sibling discount applies to E-Learning, and a late fee, where enabled, still applies to tuition only.

### Admission payment fix (server, already included)
`POST /api/fees/admission-payment` collects the one-time and yearly fees plus the **first month's tuition**. It previously **missed the first month's E-Learning**, even though the "Total due at admission" included it. The payment then fell short and left E-Learning unpaid and soon overdue. It now collects both, so the amount collected equals the total shown. Nothing changes for classes with no E-Learning fee.

### Duplicate transaction / reference ID now returns HTTP 409
`POST /api/fees/pay` and `POST /api/fees/admission-payment` previously failed with a generic **500** when the `transaction_id` had already been recorded on another payment (the database enforces uniqueness). They now return **HTTP 409** with a readable `detail`, for example `Transaction / reference ID 'UTR123' is already recorded on another payment. No payment was created. Check the reference, or leave it blank for cash.` No payment is created and no fee is changed. The app should show that message and let the user correct the reference. Cash payments with no reference are unaffected.

### Fee reports (`/fees/reports/...`, Admin and Accountant)
- **`GET /fees/reports/collection` totals corrected.** `total_collected` used to add a fee's *full* amount for every payment that touched it, so a fee paid in two instalments was counted twice (₹500 + ₹850 on a ₹1,350 fee showed ₹2,700). It now counts only what each payment put towards the fee. The response shape is unchanged. If the app sums these rows it will now match the money actually received.
- **New report endpoints** (JSON, plus `/excel` and `/pdf` variants, same query parameters as the collection report: `duration`, `start_date`, `end_date`, `class_name`, `section`, `academic_year`): `/fees/reports/paid` (also `payment_method`, `fee_component`, `fee_month`), `/fees/reports/sibling-discount`, `/fees/reports/other-discount`. Web shows them as tabs in Fees → Reports; nothing is required of the app.
- **Discount categories (new, Admin applies, Admin + Accountant read):** `GET /fees/discount-categories` (add `?include_inactive=true` for disabled ones), `POST /fees/discount-categories` and `PUT /fees/discount-categories/{id}` (Admin only; rename or enable/disable). The starting set is Staff Ward, Sibling, Merit, Other, and the school can add more.
- **`POST /fees/concession` now requires `category_id`** (HTTP 400 without it, or with an unknown or disabled category). The mobile app does not call this endpoint today. Fee entries carry the chosen `concession_category` and a `concession_applied_at` timestamp; older discounted entries have neither and must be shown as "not categorised".
- **Due report:** new `student_status` query parameter (`active` default, `inactive`, `all`) on `/fees/reports/due` and its `/excel` and `/pdf`; rows now carry `student_status`. With no parameter the result is exactly as before.
- **Sibling and Other Discount reports** filter by the date the discount was applied; `/fees/reports/other-discount` also accepts `category` (a category name, or `none` for not categorised).
- **Excel/PDF exports:** amounts in Excel are now numbers (not "Rs.500.00" text), every export ends with a TOTAL row, and the "Generated … Total rows" line was removed. Collection exports now honour `academic_year`.

---

## 4. New class
A class named **`SF. JR.`** was added ahead of `SF. SR.` in the default class list. Class pickers that hard-code the class list should include it (or, better, read it from the classes API).

---

## 5. Accountant role: new rules enforced by the server

The rules below are enforced **in the backend**, so they apply to the mobile app too. A blocked call returns **HTTP 403** with a `detail` message. The app should show that message and should not offer the blocked action to an accountant.

| Accountant can now | Accountant cannot |
|---|---|
| View and **edit student details** (`PUT /students/{id}`) | Change `is_sibling`, `sibling_student_id`, `is_active`, `fee_status`, `app_locked`, `web_login_enabled`, `user_id`, `parent_id` or `role` on a student |
| Open the admission lists and drafts (`GET /onboarding`, `/onboarding/draft/list`, required documents) and run admissions | Tick the **sibling** flag in an admission |
| Start an **upgradation** and create its fee entry; collect the upgrade fee | **Force** an upgrade or **override section capacity**; approve, reject, roll back or graduate (still admin only) |
| Collect fees | Record a **back-dated** payment |
|  | Apply a **concession** (any discount) |
|  | Set or change the **sibling discount amounts** in fee configuration |

Exact messages (HTTP 403):
- Back-dated payment (`POST /fees/pay` with a `payment_date` other than today): `Back-dated payments are not permitted for the Accountant role. Payments are recorded with today's date.`
- Concession (`POST /fees/concession`): `Access denied. Required role(s): admin. Your role: accountant`
- Sibling discount amounts in fee config: `Discounts can only be configured by an admin.`
- Sibling flag in an admission: `Sibling discount can only be applied by an admin.`
- Protected student fields: `Only an admin can change: <field names>.`
- Force upgrade or capacity override: `Only an admin can force an upgrade or override section capacity.`

Implementation notes for the app:
- For accountants, **do not send `payment_date`** (or send today's date). Today's date is accepted and ignored; the server records today.
- Admins are unaffected: back-dating and discounts still work for them.
- A student record echoed back unchanged (including protected fields with their existing values) is **not** rejected; only a real change to a protected field is.

---

## 6. What is web-only for now (not in the mobile folders)

These were built in the web application only. The mobile app may want equivalents.

1. **Collect & Print.** Web payment dialogs now have a second button that saves the payment **first**, then opens the receipt in a new tab for printing. The plain Collect button is unchanged and never prints by itself. Mobile equivalent: after a successful `POST /fees/pay`, take `payment.payment_id` from the response and call `GET /fees/receipt/{payment_id}/pdf`, then open the result in the app's print/share flow. The receipt is only requested after the payment is saved, so a retry or refresh cannot create a second payment.
2. **Fee summary in the collect dialog.** For a single fee, the web dialog shows the fee head, total fee, discount, fine and balance due before the payment fields.
3. **Double-submit guard.** The web dialogs ignore a second click while a payment is being saved. A mobile client should do the same, for example by disabling the button as soon as it is pressed.
4. The mobile web screens (`frontend/src/mobile/screens/MobileFees.js`, `MobileStudentOnboarding.js`, `MobileUpgradation.js`) already show the new fee order and receipt layout through the API; they have no Collect & Print button.

---

## 7. Quick compatibility checklist

- [ ] Fee list screens render groups as received (no client-side re-sort).
- [ ] No client-side recomputation of pending/overdue using `net_amount`.
- [ ] PDF receipt viewer, share and print handle **2 pages**.
- [ ] `fee_component` label/icon mapping includes `e_learning`.
- [ ] Monthly instalment counters allow two entries per month.
- [ ] Accountant screens hide back-date, discount and sibling controls, and show the server's 403 message when blocked.
- [ ] Class pickers include `SF. JR.`.
- [ ] Payment screens handle **HTTP 409** (duplicate transaction/reference ID) and show the server message.
- [ ] A new payment form starts with defaults (Cash, empty reference/note/amount) for every student, never carrying over the previous student's values.

## 8. How these changes were verified (for reference)

- Automated tests for each change (fee-list order for all four roles against the real endpoint, receipt layout, split breakdown, admission payment total, accountant rules, summary totals).
- An end-to-end run of the payment scenarios against a local backend: single fee, partial then completing payment, several fees in one payment, split payment, admission payment, accountant payments, and student/parent views. Receipts and totals were checked for each.
- On-screen checks of the web application as admin and accountant.
- **Not tested:** the mobile app and the mobile web screens, since they were intentionally not changed.
