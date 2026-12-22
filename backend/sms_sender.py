"""SMS delivery for OTP login.

No provider is wired in yet. Configure one with environment variables (see .env.example):

  SMS_PROVIDER=http            send through any provider that accepts an HTTP request
  SMS_HTTP_URL                 provider endpoint
  SMS_HTTP_METHOD              POST (default) or GET
  SMS_HTTP_HEADERS_JSON        extra headers, e.g. {"authkey": "..."}
  SMS_HTTP_BODY_JSON           JSON body template, e.g. {"to": "{phone}", "text": "{message}"}
  SMS_HTTP_QUERY_JSON          query-string template (for GET providers)
  SMS_SENDER_ID, SMS_DLT_TEMPLATE_ID   available as {sender_id} / {template_id} in the templates (India DLT)
  SMS_OTP_TEMPLATE             message text, default "{otp} is your Shemford School login code. It expires in {minutes} minutes."

For local development only, OTP_DEV_CONSOLE=true prints the code to the server console. That switch is ignored when
ENVIRONMENT=production, and a code is never written to a log or an API response otherwise.
"""
import json
import logging
import os

import httpx

logger = logging.getLogger("shemford.sms")


def _is_production() -> bool:
    return os.environ.get("ENVIRONMENT", os.environ.get("APP_ENV", "")).strip().lower() in ("production", "prod")


def dev_console_enabled() -> bool:
    return os.environ.get("OTP_DEV_CONSOLE", "false").strip().lower() == "true" and not _is_production()


def provider_configured() -> bool:
    return os.environ.get("SMS_PROVIDER", "").strip().lower() == "http" and bool(os.environ.get("SMS_HTTP_URL"))


def otp_login_available() -> bool:
    """OTP login is offered only when a code can actually be delivered."""
    return provider_configured() or dev_console_enabled()


def password_login_enabled() -> bool:
    """Whether STUDENTS may still sign in with a password. Set PASSWORD_LOGIN_ENABLED=false to make OTP the only student login.
    It takes effect only while OTP can actually be delivered (an SMS provider is configured), so a missing provider can
    never lock students out. It never affects admin, accountant, teacher, parent or other staff logins."""
    off = os.environ.get("PASSWORD_LOGIN_ENABLED", "true").strip().lower() == "false"
    return not (off and otp_login_available())


def _fill(template, values: dict):
    if isinstance(template, str):
        out = template
        for k, v in values.items():
            out = out.replace("{" + k + "}", str(v))
        return out
    if isinstance(template, dict):
        return {k: _fill(v, values) for k, v in template.items()}
    if isinstance(template, list):
        return [_fill(v, values) for v in template]
    return template


def build_message(otp: str, minutes: int) -> str:
    tpl = os.environ.get("SMS_OTP_TEMPLATE", "{otp} is your Shemford School login code. It expires in {minutes} minutes.")
    return tpl.replace("{otp}", otp).replace("{minutes}", str(minutes))


async def send_otp_sms(phone: str, otp: str, minutes: int) -> bool:
    """Deliver an OTP. Returns True when it was handed to a provider (or the dev console); never raises and never
    logs the code outside the dev console."""
    message = build_message(otp, minutes)
    if provider_configured():
        values = {"phone": phone, "phone10": phone[-10:], "message": message, "otp": otp,
                  "sender_id": os.environ.get("SMS_SENDER_ID", ""), "template_id": os.environ.get("SMS_DLT_TEMPLATE_ID", "")}
        try:
            headers = json.loads(os.environ.get("SMS_HTTP_HEADERS_JSON") or "{}")
            body = _fill(json.loads(os.environ.get("SMS_HTTP_BODY_JSON") or "null"), values)
            query = _fill(json.loads(os.environ.get("SMS_HTTP_QUERY_JSON") or "null"), values)
            method = os.environ.get("SMS_HTTP_METHOD", "POST").upper()
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.request(method, os.environ["SMS_HTTP_URL"], headers=headers, json=body, params=query)
            if resp.status_code >= 400:
                logger.error("SMS provider rejected the message (HTTP %s)", resp.status_code)
                return False
            return True
        except Exception as exc:   # misconfiguration or network: the caller still answers generically
            logger.error("SMS delivery failed: %s", type(exc).__name__)
            return False
    if dev_console_enabled():
        print(f"[OTP_DEV_CONSOLE] code for ******{phone[-4:]}: {otp}", flush=True)
        return True
    logger.warning("OTP requested but no SMS provider is configured; nothing was sent")
    return False
