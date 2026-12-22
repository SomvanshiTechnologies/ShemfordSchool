# Student OTP login — notes for the mobile app developer

OTP login is for **students only**. Admin, accountant, teacher, parent and other staff keep their existing password login unchanged.

New, additive endpoints. Existing `POST /api/auth/login` (password) and forgot-password are unchanged.
All of them are public (no token) and return the same login payload as password login on success.

## Is OTP offered?
`GET /api/auth/otp/config` → `{ "enabled": true|false, "otp_length": 6, "resend_after": 30, "expires_in": 300 }`
Show the "Login with OTP" option only when `enabled` is true (it is false until an SMS provider is configured on the server).

## Flow
1. `POST /api/auth/otp/request` `{ "phone": "9876500011" }`
   → `{ message, challenge_id, masked_phone, expires_in, resend_after, otp_length }`.
   The answer is identical whether or not the number is registered. 429 = cooldown or hourly limit; 503 = OTP not available.
2. `POST /api/auth/otp/verify` `{ "challenge_id": "...", "otp": "123456", "platform": "app" }`
   * One account on the number → the normal login payload: `{ token, refresh_token, user, active_session }`.
   * Several accounts on the number (siblings, parent + teacher, ...) →
     `{ requires_account_selection: true, challenge_id, accounts: [{ user_id, name, role, detail }], select_within }`.
   * Wrong / expired / used code → 400 `That code is invalid or has expired...` (5 wrong tries kill the challenge).
3. `POST /api/auth/otp/select` `{ "challenge_id": "...", "user_id": "...", "platform": "app" }` — only after step 2 asked for it, within
   `select_within` seconds, and only for a `user_id` from that list → the normal login payload.
4. `POST /api/auth/otp/resend` `{ "challenge_id": "..." }` — new code; subject to the cooldown (`resend_after`), 3 resends per
   challenge, and hourly caps per number and per IP. A new code makes the previous one invalid.

Send `"platform": "app"` so the app-only student restriction is evaluated like password login.

## Same rules as password login
Deactivated / deletion-pending accounts, `web_login_enabled` (students), role permissions, JWT + refresh-token rotation, and logout
(`POST /api/auth/logout`, which revokes the access and refresh tokens) all behave exactly as for password login. Error bodies such as
`APP_ONLY_LOGIN` and the `DELETION_PENDING` JSON are returned the same way, as 403.

## Which number reaches which account (students only)
* a student's own `phone` on the student record → that student
* a student with no `phone` of their own → the primary contact number on their record (`parent_phone`)
* siblings that share a number → the app is asked to choose the account after the code is verified (`requires_account_selection`);
  the younger child should be given a secondary number so each OTP reaches one account.
Numbers of admin / accountant / teacher / parent accounts never receive a student OTP.

## Replacing the student password
When the server runs with `PASSWORD_LOGIN_ENABLED=false` **and** an SMS provider configured, `POST /api/auth/login` returns 403
for a student account ("Students sign in with an OTP ..."). `GET /api/auth/otp/config` reports this as
`student_password_login_enabled: false`. Other roles are never affected.
