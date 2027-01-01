"""
Phase 1 Automated Security & OTP Tests for Mana Rythu Mitra.

Covers:
- Cryptographic OTP generation & salted HMAC-SHA256 storage (never plaintext)
- Server-side expiry enforcement
- Per-mobile resend cooldown & rolling window rate limiting across sessions
- Per-OTP verification attempt limits across sessions
- Previous OTP invalidation when a new OTP is issued
- Single-use enforcement (replay blocked)
- Production (DEBUG=False) non-leakage guarantees:
  - Unconfigured SMS fails closed (no OTP in HTML, JSON, session, stdout, or logs)
  - SMS gateway failure/exception fails closed (no OTP or exception text leaked)
  - Stale dev preview session key never rendered when DEBUG=False
  - SMS failure never authenticates Farmer or verifies Buyer
- End-to-end Farmer login, Farmer registration, and Buyer OTP verification
- POST-only enforcement on Farmer OTP resend
- Basic regression checks for language selection, role selection, and dashboard guards
"""

from __future__ import annotations

import io
import os
from contextlib import redirect_stdout
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.contrib.messages import get_messages
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Farmer, OTPRecord
from .services import otp_service, sms_service


def _fake_http_response(status: int = 200):
    mock_resp = MagicMock()
    mock_resp.status = status
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False
    return mock_resp


class OTPServiceSecurityTests(TestCase):
    def setUp(self):
        self.mobile = "9876543210"
        self.env_patch = patch.dict(os.environ, {}, clear=False)
        self.env_patch.start()
        os.environ.pop("SMS_PROVIDER_API_KEY", None)
        os.environ.pop("SMS_GATEWAY_URL", None)
        os.environ.pop("SMS_SENDER_ID", None)

    def tearDown(self):
        self.env_patch.stop()

    @override_settings(DEBUG=True)
    def test_otp_is_stored_hashed_never_plaintext(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            res = otp_service.issue_otp(self.mobile, "farmer_login", "English")

        self.assertTrue(res["success"])
        self.assertTrue(res["is_development_mode"])
        otp_code = res["dev_otp"]
        self.assertEqual(len(otp_code), 6)
        self.assertTrue(otp_code.isdigit())

        record = OTPRecord.objects.get(id=res["record_id"])
        self.assertNotEqual(record.otp_hash, otp_code)
        self.assertNotIn(otp_code, record.otp_hash)
        self.assertEqual(len(record.otp_hash), 64)
        self.assertEqual(record.delivery_status, "dev")

    @override_settings(DEBUG=True)
    def test_verify_otp_succeeds_once_and_blocks_replay(self):
        with redirect_stdout(io.StringIO()):
            issued = otp_service.issue_otp(self.mobile, "farmer_login", "English")
        code = issued["dev_otp"]

        ok = otp_service.verify_otp_code(self.mobile, "farmer_login", code, "English")
        self.assertTrue(ok["success"])

        replay = otp_service.verify_otp_code(self.mobile, "farmer_login", code, "English")
        self.assertFalse(replay["success"])
        self.assertEqual(replay["error_code"], "not_found")

    @override_settings(DEBUG=True)
    def test_expired_otp_is_rejected_and_invalidated(self):
        with redirect_stdout(io.StringIO()):
            issued = otp_service.issue_otp(self.mobile, "farmer_login", "English")
        code = issued["dev_otp"]

        OTPRecord.objects.filter(id=issued["record_id"]).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )

        res = otp_service.verify_otp_code(self.mobile, "farmer_login", code, "English")
        self.assertFalse(res["success"])
        self.assertEqual(res["error_code"], "expired")
        record = OTPRecord.objects.get(id=issued["record_id"])
        self.assertTrue(record.is_invalidated)

    @override_settings(DEBUG=True, OTP_RESEND_COOLDOWN_SECONDS=60)
    def test_resend_cooldown_and_previous_otp_invalidation(self):
        with redirect_stdout(io.StringIO()):
            first = otp_service.issue_otp(self.mobile, "farmer_login", "English")
        first_code = first["dev_otp"]

        # Immediate second request is blocked by cooldown
        blocked = otp_service.issue_otp(self.mobile, "farmer_login", "English")
        self.assertFalse(blocked["success"])
        self.assertEqual(blocked["error_code"], "cooldown")
        self.assertTrue(blocked["cooldown_active"])

        # Advance creation time past cooldown
        OTPRecord.objects.filter(id=first["record_id"]).update(
            created_at=timezone.now() - timedelta(seconds=61)
        )
        with redirect_stdout(io.StringIO()):
            second = otp_service.issue_otp(self.mobile, "farmer_login", "English")
        self.assertTrue(second["success"])
        second_code = second["dev_otp"]

        # First record must now be invalidated
        first_rec = OTPRecord.objects.get(id=first["record_id"])
        self.assertTrue(first_rec.is_invalidated)

        # Even if first_code happens to differ, only the second record is active
        if first_code != second_code:
            wrong = otp_service.verify_otp_code(self.mobile, "farmer_login", first_code, "English")
            self.assertFalse(wrong["success"])

        ok = otp_service.verify_otp_code(self.mobile, "farmer_login", second_code, "English")
        self.assertTrue(ok["success"])

    @override_settings(DEBUG=True, OTP_MAX_RESENDS_PER_WINDOW=3, OTP_RESEND_COOLDOWN_SECONDS=1)
    def test_rolling_window_rate_limit(self):
        for i in range(3):
            with redirect_stdout(io.StringIO()):
                res = otp_service.issue_otp(self.mobile, "buyer_register", "English")
            self.assertTrue(res["success"])
            OTPRecord.objects.filter(id=res["record_id"]).update(
                created_at=timezone.now() - timedelta(seconds=5 * (i + 1))
            )

        limited = otp_service.issue_otp(self.mobile, "buyer_register", "English")
        self.assertFalse(limited["success"])
        self.assertEqual(limited["error_code"], "rate_limited")

    @override_settings(DEBUG=True, OTP_MAX_ATTEMPTS=5)
    def test_max_attempts_invalidates_otp(self):
        with redirect_stdout(io.StringIO()):
            issued = otp_service.issue_otp(self.mobile, "farmer_login", "English")
        real_code = issued["dev_otp"]
        wrong_code = "000000" if real_code != "000000" else "999999"

        for expected_remaining in (4, 3, 2, 1):
            r = otp_service.verify_otp_code(self.mobile, "farmer_login", wrong_code, "English")
            self.assertFalse(r["success"])
            self.assertEqual(r["error_code"], "invalid")
            self.assertEqual(r["attempts_remaining"], expected_remaining)

        final = otp_service.verify_otp_code(self.mobile, "farmer_login", wrong_code, "English")
        self.assertFalse(final["success"])
        self.assertEqual(final["error_code"], "max_attempts")

        # Real code must now fail because OTP is invalidated
        after = otp_service.verify_otp_code(self.mobile, "farmer_login", real_code, "English")
        self.assertFalse(after["success"])
        self.assertEqual(after["error_code"], "not_found")


class ProductionOTPLeakPreventionTests(TestCase):
    def setUp(self):
        self.farmer = Farmer.objects.create(
            name="Test Farmer",
            mobile="9111111111",
            state="Andhra Pradesh",
            district="Guntur",
            village="Tenali",
        )
        self.env_patch = patch.dict(os.environ, {}, clear=False)
        self.env_patch.start()
        os.environ.pop("SMS_PROVIDER_API_KEY", None)
        os.environ.pop("SMS_GATEWAY_URL", None)

    def tearDown(self):
        self.env_patch.stop()

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_unconfigured_sms_in_production_fails_closed_for_farmer_login(self):
        client = Client()
        stdout_buf = io.StringIO()
        with patch("farmers.services.otp_service.generate_otp_code", return_value="482913"):
            with self.assertLogs("farmers.services.sms_service", level="ERROR") as logs:
                with redirect_stdout(stdout_buf):
                    resp = client.post(reverse("login_farmer"), {
                        "mobile": self.farmer.mobile,
                        "active_language": "English",
                    })

        self.assertEqual(resp.status_code, 503)
        self.assertNotIn("482913", resp.content.decode("utf-8"))
        self.assertNotIn("482913", stdout_buf.getvalue())
        self.assertNotIn("482913", "\n".join(logs.output))
        self.assertNotIn("482913", str(list(get_messages(resp.wsgi_request))))
        self.assertIsNone(client.session.get("farmer_id"))
        self.assertIsNone(client.session.get("otp"))
        self.assertIsNone(client.session.get("otp_dev_preview"))

        rec = OTPRecord.objects.filter(mobile=self.farmer.mobile).first()
        self.assertIsNotNone(rec)
        self.assertEqual(rec.delivery_status, "failed")
        self.assertTrue(rec.is_invalidated)

        # Even attempting to verify that OTP must fail
        verify_res = otp_service.verify_otp_code(self.farmer.mobile, "farmer_login", "482913")
        self.assertFalse(verify_res["success"])

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_sms_gateway_exception_in_production_does_not_leak_otp_or_error(self):
        os.environ["SMS_PROVIDER_API_KEY"] = "super-secret-api-key"
        os.environ["SMS_GATEWAY_URL"] = "https://sms.example.test/send"

        client = Client()
        stdout_buf = io.StringIO()
        with patch("farmers.services.otp_service.generate_otp_code", return_value="739204"):
            with patch("urllib.request.urlopen", side_effect=RuntimeError("secret-provider-detail-739204")):
                with self.assertLogs("farmers.services.sms_service", level="ERROR") as logs:
                    with redirect_stdout(stdout_buf):
                        resp = client.post(reverse("buyer_request_otp"), {
                            "mobile": "9222222222",
                        })

        self.assertEqual(resp.status_code, 502)
        data = resp.json()
        self.assertFalse(data["success"])
        self.assertNotIn("dev_otp", data)
        body = resp.content.decode("utf-8")
        self.assertNotIn("739204", body)
        self.assertNotIn("secret-provider-detail", body)
        self.assertNotIn("super-secret-api-key", body)
        self.assertNotIn("739204", stdout_buf.getvalue())
        self.assertNotIn("739204", "\n".join(logs.output))
        self.assertNotIn("secret-provider-detail", "\n".join(logs.output))
        self.assertNotIn("super-secret-api-key", "\n".join(logs.output))
        self.assertIsNone(client.session.get("buyer_verified_mobile"))

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_unconfigured_sms_in_production_fails_closed_for_buyer(self):
        client = Client()
        with patch("farmers.services.otp_service.generate_otp_code", return_value="551234"):
            with self.assertLogs("farmers.services.sms_service", level="ERROR") as logs:
                resp = client.post(reverse("buyer_request_otp"), {"mobile": "9333333333"})

        self.assertEqual(resp.status_code, 502)
        data = resp.json()
        self.assertFalse(data["success"])
        self.assertIsNone(data.get("dev_otp"))
        self.assertNotIn("551234", resp.content.decode("utf-8"))
        self.assertNotIn("551234", "\n".join(logs.output))

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_stale_dev_otp_in_session_never_rendered_when_debug_false(self):
        client = Client()
        session = client.session
        session["otp_mobile"] = self.farmer.mobile
        session["otp_action"] = "login"
        session["otp_dev_preview"] = "654321"
        session.save()

        resp = client.get(reverse("verify_otp"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("654321", resp.content.decode("utf-8"))

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_production_sms_rejects_http_gateway(self):
        os.environ["SMS_PROVIDER_API_KEY"] = "key"
        os.environ["SMS_GATEWAY_URL"] = "http://insecure.example.test/send"

        with self.assertLogs("farmers.services.sms_service", level="ERROR"):
            res = sms_service.send_otp_sms("9444444444", "112233", purpose="farmer_login")
        self.assertFalse(res["sent"])
        self.assertFalse(res["is_development_mode"])
        self.assertIsNone(res["dev_otp"])

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_full_farmer_login_register_and_buyer_otp_with_mocked_sms(self):
        os.environ["SMS_PROVIDER_API_KEY"] = "configured-key"
        os.environ["SMS_GATEWAY_URL"] = "https://sms.example.test/send"

        # 1. Farmer login flow
        client = Client()
        with patch("farmers.services.otp_service.generate_otp_code", return_value="135791"):
            with patch("urllib.request.urlopen", return_value=_fake_http_response(200)):
                r1 = client.post(reverse("login_farmer"), {
                    "mobile": self.farmer.mobile,
                    "active_language": "English",
                })
        self.assertRedirects(r1, reverse("verify_otp"))
        self.assertIsNone(client.session.get("otp"))
        self.assertIsNone(client.session.get("otp_dev_preview"))

        r2 = client.get(reverse("verify_otp"))
        self.assertNotIn("135791", r2.content.decode("utf-8"))

        # GET resend must not issue a new OTP
        before_count = OTPRecord.objects.filter(mobile=self.farmer.mobile).count()
        client.get(reverse("resend_otp"))
        self.assertEqual(OTPRecord.objects.filter(mobile=self.farmer.mobile).count(), before_count)

        # Verify succeeds and authenticates farmer
        r3 = client.post(reverse("verify_otp"), {"otp": "135791"})
        self.assertRedirects(r3, reverse("farmer_dashboard"))
        self.assertEqual(client.session.get("farmer_id"), self.farmer.id)

        # 2. Farmer registration flow
        reg_client = Client()
        with patch("farmers.services.otp_service.generate_otp_code", return_value="246802"):
            with patch("urllib.request.urlopen", return_value=_fake_http_response(200)):
                rr1 = reg_client.post(reverse("register_farmer"), {
                    "name": "New Farmer",
                    "mobile": "9555555555",
                    "state": "Andhra Pradesh",
                    "district": "Krishna",
                    "village": "Gudivada",
                    "active_language": "Telugu",
                })
        self.assertRedirects(rr1, reverse("verify_otp"))
        self.assertFalse(Farmer.objects.filter(mobile="9555555555").exists())

        rr2 = reg_client.post(reverse("verify_otp"), {"otp": "246802"})
        self.assertRedirects(rr2, reverse("farmer_dashboard"))
        self.assertTrue(Farmer.objects.filter(mobile="9555555555").exists())

        # 3. Buyer OTP request + verify + per-mobile cooldown across separate client session
        b1 = Client()
        with patch("farmers.services.otp_service.generate_otp_code", return_value="908172"):
            with patch("urllib.request.urlopen", return_value=_fake_http_response(200)):
                br1 = b1.post(reverse("buyer_request_otp"), {"mobile": "9666666666"})
        self.assertEqual(br1.status_code, 200)
        bdata = br1.json()
        self.assertTrue(bdata["success"])
        self.assertFalse(bdata["is_development_mode"])
        self.assertIsNone(bdata["dev_otp"])
        self.assertNotIn("908172", br1.content.decode("utf-8"))

        # Separate client session must still hit per-mobile cooldown
        b2 = Client()
        br_cd = b2.post(reverse("buyer_request_otp"), {"mobile": "9666666666"})
        self.assertEqual(br_cd.status_code, 429)

        bv = b1.post(reverse("buyer_verify_otp"), {"mobile": "9666666666", "otp": "908172"})
        self.assertEqual(bv.status_code, 200)
        self.assertTrue(bv.json()["success"])
        self.assertEqual(b1.session.get("buyer_verified_mobile"), "9666666666")

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_cross_session_attempt_limit_enforced_per_mobile(self):
        os.environ["SMS_PROVIDER_API_KEY"] = "configured-key"
        os.environ["SMS_GATEWAY_URL"] = "https://sms.example.test/send"

        with patch("farmers.services.otp_service.generate_otp_code", return_value="888888"):
            with patch("urllib.request.urlopen", return_value=_fake_http_response(200)):
                issued = otp_service.issue_otp("9777777777", "farmer_login")
        self.assertTrue(issued["success"])

        # Exhaust attempts across 5 different clients/sessions
        for _ in range(5):
            c = Client()
            s = c.session
            s["otp_mobile"] = "9777777777"
            s["otp_action"] = "login"
            s.save()
            r = c.post(reverse("verify_otp"), {"otp": "123456"})
            self.assertEqual(r.status_code, 400)

        # Even correct OTP in a fresh session must fail
        c_ok = Client()
        s = c_ok.session
        s["otp_mobile"] = "9777777777"
        s["otp_action"] = "login"
        s.save()
        r_ok = c_ok.post(reverse("verify_otp"), {"otp": "888888"})
        self.assertEqual(r_ok.status_code, 400)
        self.assertIsNone(c_ok.session.get("farmer_id"))

    def test_basic_onboarding_and_dashboard_guard_regression(self):
        client = Client()
        self.assertEqual(client.get(reverse("select_language")).status_code, 200)
        # Unauthenticated farmer cannot access dashboard
        self.assertRedirects(client.get(reverse("farmer_dashboard")), reverse("login_farmer"))
        # Trader role cannot access farmer login/dashboard
        s = client.session
        s["active_language"] = "English"
        s["selected_role"] = "trader"
        s.save()
        self.assertRedirects(client.get(reverse("farmer_dashboard")), reverse("auth_options"))
        self.assertRedirects(client.get(reverse("login_farmer")), reverse("auth_options"))

    @override_settings(DEBUG=True, OTP_MAX_GLOBAL_PER_WINDOW=2, OTP_RESEND_COOLDOWN_SECONDS=1)
    def test_cross_purpose_global_otp_rate_limit(self):
        with redirect_stdout(io.StringIO()):
            r1 = otp_service.issue_otp("9888888881", "farmer_login", "English")
            r2 = otp_service.issue_otp("9888888881", "renter_login", "English")
        self.assertTrue(r1["success"])
        self.assertTrue(r2["success"])
        r3 = otp_service.issue_otp("9888888881", "buyer_register", "English")
        self.assertFalse(r3["success"])
        self.assertEqual(r3["error_code"], "rate_limited")

    @override_settings(DEBUG=True, OTP_MAX_PER_IP_PER_WINDOW=2)
    def test_per_ip_otp_throttle(self):
        from django.core.cache import cache
        cache.clear()
        with redirect_stdout(io.StringIO()):
            r1 = otp_service.issue_otp("9888888891", "farmer_login", "English", client_ip="203.0.113.10")
            r2 = otp_service.issue_otp("9888888892", "farmer_login", "English", client_ip="203.0.113.10")
        self.assertTrue(r1["success"])
        self.assertTrue(r2["success"])
        r3 = otp_service.issue_otp("9888888893", "farmer_login", "English", client_ip="203.0.113.10")
        self.assertFalse(r3["success"])
        self.assertEqual(r3["error_code"], "rate_limited")
        cache.clear()

    def test_cleanup_expired_otps_command(self):
        from django.core.management import call_command

        old_used = OTPRecord.objects.create(
            mobile="9888888871", purpose="farmer_login", otp_hash="a" * 64, salt="b" * 32,
            expires_at=timezone.now() - timedelta(days=3), is_used=True, is_invalidated=True, delivery_status="sent",
        )
        OTPRecord.objects.filter(id=old_used.id).update(created_at=timezone.now() - timedelta(days=3))
        fresh = OTPRecord.objects.create(
            mobile="9888888872", purpose="farmer_login", otp_hash="c" * 64, salt="d" * 32,
            expires_at=timezone.now() + timedelta(minutes=5), is_used=False, is_invalidated=False, delivery_status="sent",
        )

        out = io.StringIO()
        call_command("cleanup_expired_otps", "--days", "1", stdout=out)
        self.assertFalse(OTPRecord.objects.filter(id=old_used.id).exists())
        self.assertTrue(OTPRecord.objects.filter(id=fresh.id).exists())

    def test_logout_clears_stale_otp_keys_and_security_settings(self):
        from django.conf import settings as dj_settings

        self.assertTrue(dj_settings.SESSION_COOKIE_HTTPONLY)
        self.assertTrue(dj_settings.CSRF_COOKIE_HTTPONLY)
        self.assertEqual(dj_settings.SESSION_COOKIE_SAMESITE, "Lax")
        self.assertEqual(dj_settings.CSRF_COOKIE_SAMESITE, "Lax")
        self.assertTrue(dj_settings.SECURE_CONTENT_TYPE_NOSNIFF)
        self.assertEqual(dj_settings.X_FRAME_OPTIONS, "DENY")

        client = Client()
        s = client.session
        s["farmer_id"] = self.farmer.id
        s["otp_mobile"] = self.farmer.mobile
        s["otp_dev_preview"] = "123456"
        s["buyer_otp_mobile"] = "9000000000"
        s["buyer_verified_mobile"] = "9000000000"
        s.save()

        client.get(reverse("logout_farmer"))
        self.assertIsNone(client.session.get("otp_mobile"))
        self.assertIsNone(client.session.get("otp_dev_preview"))

        client.get(reverse("buyer_logout"))
        self.assertIsNone(client.session.get("buyer_otp_mobile"))
        self.assertIsNone(client.session.get("buyer_verified_mobile"))

    def test_sell_crop_rejects_disguised_fake_photo(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        client = Client()
        s = client.session
        s["selected_role"] = "farmer"
        s["farmer_id"] = self.farmer.id
        s["farmer_name"] = self.farmer.name
        s["active_language"] = "English"
        s.save()

        resp = client.post(reverse("sell_crop"), {
            "crop_choice": "custom",
            "custom_crop_name": "Paddy",
            "quantity": "10",
            "quantity_unit": "quintal",
            "expected_price": "2200",
            "state": "Andhra Pradesh",
            "district": "Guntur",
            "market_location": "Tenali",
            "crop_photo": SimpleUploadedFile("paddy.jpg", b"<script>not an image</script>", content_type="image/jpeg"),
        })
        self.assertEqual(resp.status_code, 400)
        self.assertIn("not a valid or readable image", resp.content.decode("utf-8"))

    @override_settings(DEBUG=True)
    def test_dev_mode_displays_otp_on_page_for_farmer_and_buyer(self):
        # 1. Farmer login shows OTP on /verify-otp/ and authenticates
        client = Client()
        with patch("farmers.services.otp_service.generate_otp_code", return_value="314159"):
            with redirect_stdout(io.StringIO()):
                r1 = client.post(reverse("login_farmer"), {
                    "mobile": self.farmer.mobile,
                    "active_language": "English",
                })
        self.assertRedirects(r1, reverse("verify_otp"))
        page = client.get(reverse("verify_otp"))
        self.assertEqual(page.status_code, 200)
        self.assertIn("314159", page.content.decode("utf-8"))
        self.assertIn("demo-otp-banner", page.content.decode("utf-8"))

        # Wrong OTP retains remaining attempts and still shows valid dev OTP
        wrong = client.post(reverse("verify_otp"), {"otp": "000000"})
        self.assertEqual(wrong.status_code, 400)
        self.assertIn("314159", wrong.content.decode("utf-8"))

        # Correct OTP authenticates and clears dev preview
        ok = client.post(reverse("verify_otp"), {"otp": "314159"})
        self.assertRedirects(ok, reverse("farmer_dashboard"))
        self.assertIsNone(client.session.get("otp_dev_preview"))

        # 2. Farmer registration shows OTP on /verify-otp/
        reg = Client()
        with patch("farmers.services.otp_service.generate_otp_code", return_value="271828"):
            with redirect_stdout(io.StringIO()):
                rr = reg.post(reverse("register_farmer"), {
                    "name": "Dev Reg Farmer",
                    "mobile": "9444444499",
                    "state": "Andhra Pradesh",
                    "district": "Guntur",
                    "village": "Tenali",
                    "active_language": "Telugu",
                })
        self.assertRedirects(rr, reverse("verify_otp"))
        self.assertIn("271828", reg.get(reverse("verify_otp")).content.decode("utf-8"))

        # 3. Buyer OTP request returns dev_otp for same-page display and verifies
        b = Client()
        with patch("farmers.services.otp_service.generate_otp_code", return_value="161803"):
            with redirect_stdout(io.StringIO()):
                br = b.post(reverse("buyer_request_otp"), {"mobile": "9333333399"})
        self.assertEqual(br.status_code, 200)
        bdata = br.json()
        self.assertTrue(bdata["success"])
        self.assertTrue(bdata["is_development_mode"])
        self.assertEqual(bdata["dev_otp"], "161803")

        bv = b.post(reverse("buyer_verify_otp"), {"mobile": "9333333399", "otp": "161803"})
        self.assertEqual(bv.status_code, 200)
        self.assertTrue(bv.json()["success"])

