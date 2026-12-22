"""OTP login: number handling, code hashing and the rules for when an OTP may be offered or printed."""
import importlib

from routes import otp_auth
import sms_sender


def test_phone_numbers_are_matched_however_they_are_typed():
    assert otp_auth.normalize_phone("98765 00011") == "9876500011"
    assert otp_auth.normalize_phone("+91-98765-00011") == "9876500011"
    assert otp_auth.normalize_phone("09876500011") == "9876500011"
    assert otp_auth.normalize_phone("12345") is None
    assert otp_auth.normalize_phone(None) is None


def test_code_is_stored_as_a_keyed_hash_bound_to_its_challenge():
    h = otp_auth._hash_otp("chal_1", "123456")
    assert len(h) == 64 and "123456" not in h
    assert h == otp_auth._hash_otp("chal_1", "123456")
    assert h != otp_auth._hash_otp("chal_2", "123456")      # a code from another challenge does not verify
    assert h != otp_auth._hash_otp("chal_1", "654321")


def test_otp_is_unavailable_until_a_provider_is_configured(monkeypatch):
    for k in ("SMS_PROVIDER", "SMS_HTTP_URL", "OTP_DEV_CONSOLE", "ENVIRONMENT"):
        monkeypatch.delenv(k, raising=False)
    assert sms_sender.otp_login_available() is False
    monkeypatch.setenv("SMS_PROVIDER", "http")
    monkeypatch.setenv("SMS_HTTP_URL", "https://sms.example/send")
    assert sms_sender.otp_login_available() is True


def test_dev_console_is_never_honoured_in_production(monkeypatch):
    monkeypatch.setenv("OTP_DEV_CONSOLE", "true")
    monkeypatch.delenv("SMS_PROVIDER", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "development")
    assert sms_sender.dev_console_enabled() is True
    monkeypatch.setenv("ENVIRONMENT", "production")
    assert sms_sender.dev_console_enabled() is False
    assert sms_sender.otp_login_available() is False


def test_provider_templates_are_filled_without_touching_other_text():
    out = sms_sender._fill({"to": "91{phone10}", "text": "{message}", "n": 5, "tags": ["{sender_id}"]},
                           {"phone10": "9876500011", "message": "hi", "sender_id": "SHMFRD"})
    assert out == {"to": "919876500011", "text": "hi", "n": 5, "tags": ["SHMFRD"]}
    assert "123456" in sms_sender.build_message("123456", 5) and "5 minutes" in sms_sender.build_message("123456", 5)


def test_student_password_login_can_be_replaced_but_never_without_a_working_sms_provider(monkeypatch):
    for k in ("SMS_PROVIDER", "SMS_HTTP_URL", "OTP_DEV_CONSOLE", "ENVIRONMENT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PASSWORD_LOGIN_ENABLED", "false")
    # no SMS provider: the switch is ignored, passwords keep working (nobody is locked out)
    assert sms_sender.password_login_enabled() is True
    # provider configured: student passwords are off (staff roles are never affected: see test_staff_login_unaffected)
    monkeypatch.setenv("SMS_PROVIDER", "http")
    monkeypatch.setenv("SMS_HTTP_URL", "https://sms.example/send")
    assert sms_sender.password_login_enabled() is False
    monkeypatch.setenv("PASSWORD_LOGIN_ENABLED", "true")
    assert sms_sender.password_login_enabled() is True
