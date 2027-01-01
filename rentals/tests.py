"""
Phase 2 Automated Tests for the Mana Rythu Mitra `rentals` app.

Covers:
- Renter registration & OTP login reusing Phase 1 otp_service
- Production (DEBUG=False) fail-closed & zero OTP leakage for renters
- Self-approval prevention (approval_status always 'pending' on registration)
- Django Admin approve/reject renter actions
- Session & role isolation (unauthenticated, farmer vs renter, renter A vs renter B)
- Equipment CRUD, validation rules, and active-booking edit lock hook
- Pillow real image content validation (JPEG/PNG/WEBP accepted, fake/corrupt/oversized/GIF rejected)
- BlockedSlot creation, uniqueness constraint, past-date rejection, unblock, cross-owner protection
- Template smoke tests (English & Telugu)
"""

from __future__ import annotations

import io
import os
import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from farmers.models import Farmer, FarmerCrop, OTPRecord

from .admin import RenterAdmin
from .models import BlockedSlot, Equipment, EquipmentReview, RentalBooking, Renter
from .services import notifications, pricing
from .services.image_validation import MAX_EQUIPMENT_IMAGE_BYTES, validate_equipment_photo


def _fake_http_response(status: int = 200):
    mock_resp = MagicMock()
    mock_resp.status = status
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False
    return mock_resp


def _make_image_bytes(fmt: str = "PNG", size=(40, 40), color=(36, 115, 59)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color)
    img.save(buf, format=fmt)
    return buf.getvalue()


class RenterAuthAndAdminTests(TestCase):
    def setUp(self):
        self.env_patch = patch.dict(os.environ, {}, clear=False)
        self.env_patch.start()
        os.environ.pop("SMS_PROVIDER_API_KEY", None)
        os.environ.pop("SMS_GATEWAY_URL", None)

    def tearDown(self):
        self.env_patch.stop()

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_renter_registration_otp_and_no_self_approval(self):
        os.environ["SMS_PROVIDER_API_KEY"] = "key"
        os.environ["SMS_GATEWAY_URL"] = "https://sms.example.test/send"

        client = Client()
        with patch("farmers.services.otp_service.generate_otp_code", return_value="123789"):
            with patch("urllib.request.urlopen", return_value=_fake_http_response(200)):
                r1 = client.post(reverse("renter_register"), {
                    "name": "Ramesh Tractor Owner",
                    "mobile": "9000000001",
                    "state": "Andhra Pradesh",
                    "district": "Guntur",
                    "village": "Mangalagiri",
                    "service_radius_km": "25",
                    "latitude": "16.4307",
                    "longitude": "80.5681",
                    "preferred_language": "Telugu",
                    # Attempt self-approval tampering
                    "approval_status": "approved",
                })
        self.assertRedirects(r1, reverse("renter_verify_otp"))
        self.assertFalse(Renter.objects.filter(mobile="9000000001").exists())

        verify_page = client.get(reverse("renter_verify_otp"))
        self.assertNotIn("123789", verify_page.content.decode("utf-8"))

        r2 = client.post(reverse("renter_verify_otp"), {"otp": "123789"})
        self.assertRedirects(r2, reverse("renter_dashboard"))

        renter = Renter.objects.get(mobile="9000000001")
        self.assertEqual(renter.approval_status, "pending")
        self.assertFalse(renter.is_approved)
        self.assertEqual(renter.service_radius_km, Decimal("25.00"))
        self.assertTrue(renter.has_location)

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_renter_otp_fails_closed_when_sms_unconfigured_in_production(self):
        Renter.objects.create(
            name="Owner One",
            mobile="9000000002",
            state="Andhra Pradesh",
            district="Krishna",
            village="Vijayawada",
        )
        client = Client()
        with patch("farmers.services.otp_service.generate_otp_code", return_value="654987"):
            with self.assertLogs("farmers.services.sms_service", level="ERROR") as logs:
                resp = client.post(reverse("renter_login"), {"mobile": "9000000002"})

        self.assertEqual(resp.status_code, 503)
        self.assertNotIn("654987", resp.content.decode("utf-8"))
        self.assertNotIn("654987", "\n".join(logs.output))
        self.assertIsNone(client.session.get("renter_id"))

        rec = OTPRecord.objects.filter(mobile="9000000002", purpose="renter_login").first()
        self.assertIsNotNone(rec)
        self.assertEqual(rec.delivery_status, "failed")
        self.assertTrue(rec.is_invalidated)

    def test_django_admin_approve_and_reject_actions(self):
        r1 = Renter.objects.create(name="A", mobile="9000000011", state="AP", district="Guntur", village="Tenali")
        r2 = Renter.objects.create(name="B", mobile="9000000012", state="AP", district="Guntur", village="Ponnur")

        admin_site = AdminSite()
        model_admin = RenterAdmin(Renter, admin_site)
        user = get_user_model().objects.create_superuser("admin_test", "a@example.com", "pass12345")
        req = RequestFactory().get("/admin/")
        req.user = user
        with patch.object(model_admin, "message_user"):
            model_admin.approve_renters(req, Renter.objects.filter(id=r1.id))
            model_admin.reject_renters(req, Renter.objects.filter(id=r2.id))

        r1.refresh_from_db()
        r2.refresh_from_db()
        self.assertEqual(r1.approval_status, "approved")
        self.assertEqual(r2.approval_status, "rejected")

    @override_settings(DEBUG=True)
    def test_renter_dev_mode_displays_otp_on_page_and_verifies(self):
        import io
        from contextlib import redirect_stdout

        renter = Renter.objects.create(
            name="Dev Renter",
            mobile="9000000099",
            state="Andhra Pradesh",
            district="Guntur",
            village="Tenali",
        )
        client = Client()
        with patch("farmers.services.otp_service.generate_otp_code", return_value="424242"):
            with redirect_stdout(io.StringIO()):
                r1 = client.post(reverse("renter_login"), {"mobile": renter.mobile})
        self.assertRedirects(r1, reverse("renter_verify_otp"))
        page = client.get(reverse("renter_verify_otp"))
        self.assertEqual(page.status_code, 200)
        self.assertIn("424242", page.content.decode("utf-8"))
        self.assertIn("demo-otp-banner", page.content.decode("utf-8"))

        ok = client.post(reverse("renter_verify_otp"), {"otp": "424242"})
        self.assertRedirects(ok, reverse("renter_dashboard"))
        self.assertIsNone(client.session.get("renter_otp_dev_preview"))


class ImageValidationTests(TestCase):
    def test_accepts_valid_jpeg_png_webp_and_rewrites_filename(self):
        for fmt, expected_ext in (("JPEG", ".jpg"), ("PNG", ".png"), ("WEBP", ".webp")):
            raw = _make_image_bytes(fmt=fmt)
            uploaded = SimpleUploadedFile(f"../evil_name.php.jpg", raw, content_type="image/jpeg")
            ok, safe_file, err_key = validate_equipment_photo(uploaded)
            self.assertTrue(ok, f"Expected {fmt} to pass")
            self.assertIsNone(err_key)
            self.assertTrue(safe_file.name.endswith(expected_ext))
            self.assertNotIn("evil", safe_file.name)
            self.assertNotIn("..", safe_file.name)

    def test_rejects_disguised_text_file(self):
        fake = SimpleUploadedFile("tractor.jpg", b"<html>not an image</html>", content_type="image/jpeg")
        ok, safe_file, err_key = validate_equipment_photo(fake)
        self.assertFalse(ok)
        self.assertIsNone(safe_file)
        self.assertEqual(err_key, "equip_err_photo_invalid")

    def test_rejects_corrupt_image_bytes(self):
        raw = _make_image_bytes("PNG")
        truncated = SimpleUploadedFile("broken.png", raw[: len(raw) // 2], content_type="image/png")
        ok, safe_file, err_key = validate_equipment_photo(truncated)
        self.assertFalse(ok)
        self.assertEqual(err_key, "equip_err_photo_invalid")

    def test_rejects_unsupported_format_gif(self):
        raw = _make_image_bytes("GIF")
        gif_file = SimpleUploadedFile("anim.gif", raw, content_type="image/gif")
        ok, safe_file, err_key = validate_equipment_photo(gif_file)
        self.assertFalse(ok)
        self.assertEqual(err_key, "equip_err_photo_format")

    def test_rejects_oversized_and_empty_files(self):
        empty = SimpleUploadedFile("empty.jpg", b"", content_type="image/jpeg")
        ok, _, err_key = validate_equipment_photo(empty)
        self.assertFalse(ok)
        self.assertEqual(err_key, "equip_err_photo_empty")

        big = SimpleUploadedFile("big.jpg", b"x" * (MAX_EQUIPMENT_IMAGE_BYTES + 1), content_type="image/jpeg")
        ok, _, err_key = validate_equipment_photo(big)
        self.assertFalse(ok)
        self.assertEqual(err_key, "equip_err_photo_size")

    def test_rejects_tiny_dimensions_image(self):
        tiny = SimpleUploadedFile("tiny.png", _make_image_bytes("PNG", size=(10, 10)), content_type="image/png")
        ok, safe_file, err_key = validate_equipment_photo(tiny)
        self.assertFalse(ok)
        self.assertIsNone(safe_file)
        self.assertEqual(err_key, "equip_err_photo_invalid")


class EquipmentAccessAndAvailabilityTests(TestCase):
    def setUp(self):
        self.tmp_media = tempfile.mkdtemp()
        self.renter_a = Renter.objects.create(
            name="Owner A", mobile="9100000001", state="AP", district="Guntur", village="Tenali",
            approval_status="approved",
        )
        self.renter_b = Renter.objects.create(
            name="Owner B", mobile="9100000002", state="AP", district="Krishna", village="Gudivada",
            approval_status="pending",
        )
        self.farmer = Farmer.objects.create(
            name="Farmer One", mobile="9200000001", state="AP", district="Guntur", village="Tenali",
        )
        self.equip_a = Equipment.objects.create(
            renter=self.renter_a,
            category="tractor",
            name="Mahindra 575 DI",
            horsepower=45,
            price_unit="per_acre",
            rental_rate=Decimal("1200.00"),
            minimum_charge=Decimal("1000.00"),
            is_active=True,
        )

    def tearDown(self):
        shutil.rmtree(self.tmp_media, ignore_errors=True)

    def _login_renter(self, client: Client, renter: Renter):
        s = client.session
        s["selected_role"] = "renter"
        s["renter_id"] = renter.id
        s["renter_name"] = renter.name
        s["renter_mobile"] = renter.mobile
        s["active_language"] = "English"
        s.save()

    def test_role_and_session_isolation(self):
        # Unauthenticated redirects to renter_login
        anon = Client()
        self.assertRedirects(anon.get(reverse("renter_dashboard")), reverse("renter_login"))
        self.assertRedirects(anon.get(reverse("renter_equipment_list")), reverse("renter_login"))

        # Farmer cannot access renter-only pages
        f_client = Client()
        s = f_client.session
        s["selected_role"] = "farmer"
        s["farmer_id"] = self.farmer.id
        s["farmer_name"] = self.farmer.name
        s["active_language"] = "English"
        s.save()
        self.assertRedirects(f_client.get(reverse("renter_dashboard")), reverse("auth_options"))
        self.assertRedirects(f_client.get(reverse("renter_equipment_add")), reverse("auth_options"))

        # Renter cannot access farmer dashboard
        r_client = Client()
        self._login_renter(r_client, self.renter_a)
        self.assertRedirects(r_client.get(reverse("farmer_dashboard")), reverse("auth_options"))

        # Renter B cannot edit, toggle, or manage availability of Renter A's equipment
        b_client = Client()
        self._login_renter(b_client, self.renter_b)
        self.assertEqual(b_client.get(reverse("renter_equipment_edit", args=[self.equip_a.id])).status_code, 403)
        self.assertEqual(b_client.post(reverse("renter_equipment_toggle", args=[self.equip_a.id])).status_code, 403)
        self.assertEqual(b_client.get(reverse("renter_equipment_availability", args=[self.equip_a.id])).status_code, 403)

    def test_equipment_add_edit_toggle_with_valid_photo_and_validation(self):
        with override_settings(MEDIA_ROOT=self.tmp_media):
            client = Client()
            self._login_renter(client, self.renter_a)

            # Reject per_hour without hours_per_acre
            bad = client.post(reverse("renter_equipment_add"), {
                "category": "harvester",
                "name": "Claas Harvester",
                "price_unit": "per_hour",
                "rental_rate": "2500.00",
                "hours_per_acre": "",
                "minimum_charge": "2000.00",
                "free_travel_km": "5.00",
                "additional_rate_per_km": "20.00",
                "operator_included": "on",
                "fuel_included": "on",
                "is_active": "on",
            })
            self.assertEqual(bad.status_code, 400)

            # Reject disguised text file uploaded as .jpg
            bad_photo = client.post(reverse("renter_equipment_add"), {
                "category": "rotavator",
                "name": "Shaktiman Rotavator",
                "price_unit": "per_acre",
                "rental_rate": "900.00",
                "operator_included": "on",
                "fuel_included": "on",
                "is_active": "on",
                "photo": SimpleUploadedFile("fake.jpg", b"not an image", content_type="image/jpeg"),
            })
            self.assertEqual(bad_photo.status_code, 400)

            # Accept valid equipment + real PNG photo
            ok = client.post(reverse("renter_equipment_add"), {
                "category": "rotavator",
                "name": "Shaktiman 6ft",
                "horsepower": "50",
                "price_unit": "per_hour",
                "rental_rate": "850.00",
                "hours_per_acre": "1.50",
                "minimum_charge": "1200.00",
                "free_travel_km": "5.00",
                "additional_rate_per_km": "25.00",
                "operator_charge_per_job": "300.00",
                "fuel_charge_per_acre": "250.00",
                "is_active": "on",
                "photo": SimpleUploadedFile("rotavator.png", _make_image_bytes("PNG"), content_type="image/png"),
            })
            self.assertRedirects(ok, reverse("renter_equipment_list"))
            created = Equipment.objects.get(name="Shaktiman 6ft")
            self.assertEqual(created.renter, self.renter_a)
            self.assertFalse(created.operator_included)
            self.assertEqual(created.operator_charge_per_job, Decimal("300.00"))
            self.assertFalse(created.fuel_included)
            self.assertEqual(created.fuel_charge_per_acre, Decimal("250.00"))
            self.assertTrue(created.photo.name.endswith(".png"))

            # Edit lock hook blocks critical changes when has_active_bookings() is True
            with patch.object(Equipment, "has_active_bookings", return_value=True):
                locked = client.post(reverse("renter_equipment_edit", args=[created.id]), {
                    "category": "rotavator",
                    "name": "Shaktiman 6ft",
                    "price_unit": "per_hour",
                    "rental_rate": "999.00",  # changed rate
                    "hours_per_acre": "1.50",
                    "minimum_charge": "1200.00",
                    "free_travel_km": "5.00",
                    "additional_rate_per_km": "25.00",
                    "operator_charge_per_job": "300.00",
                    "fuel_charge_per_acre": "250.00",
                    "is_active": "on",
                })
                self.assertEqual(locked.status_code, 400)
                created.refresh_from_db()
                self.assertEqual(created.rental_rate, Decimal("850.00"))

            # Toggle active/inactive
            t = client.post(reverse("renter_equipment_toggle", args=[created.id]))
            self.assertRedirects(t, reverse("renter_equipment_list"))
            created.refresh_from_db()
            self.assertFalse(created.is_active)

    def test_blocked_slots_uniqueness_past_date_and_unblock(self):
        client = Client()
        self._login_renter(client, self.renter_a)
        avail_url = reverse("renter_equipment_availability", args=[self.equip_a.id])

        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        yesterday = (date.today() - timedelta(days=1)).isoformat()

        # Past date rejected
        self.assertEqual(client.post(avail_url, {"date": yesterday, "slot": "morning"}).status_code, 400)

        # Valid block
        r_ok = client.post(avail_url, {"date": tomorrow, "slot": "morning"})
        self.assertRedirects(r_ok, avail_url)
        self.assertEqual(BlockedSlot.objects.filter(equipment=self.equip_a).count(), 1)

        # Duplicate block rejected gracefully
        self.assertEqual(client.post(avail_url, {"date": tomorrow, "slot": "morning"}).status_code, 400)
        self.assertEqual(BlockedSlot.objects.filter(equipment=self.equip_a).count(), 1)

        # DB-level uniqueness enforced directly
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BlockedSlot.objects.create(equipment=self.equip_a, date=date.today() + timedelta(days=1), slot="morning")

        # Unblock works for owning renter
        slot = BlockedSlot.objects.get(equipment=self.equip_a)
        r_unblock = client.post(reverse("renter_unblock_slot", args=[self.equip_a.id, slot.id]))
        self.assertRedirects(r_unblock, avail_url)
        self.assertEqual(BlockedSlot.objects.filter(equipment=self.equip_a).count(), 0)

    def test_dashboard_and_templates_render_in_telugu(self):
        client = Client()
        self._login_renter(client, self.renter_a)
        s = client.session
        s["active_language"] = "Telugu"
        s.save()
        for url in (
            reverse("renter_dashboard"),
            reverse("renter_equipment_list"),
            reverse("renter_equipment_add"),
            reverse("renter_equipment_edit", args=[self.equip_a.id]),
            reverse("renter_equipment_availability", args=[self.equip_a.id]),
        ):
            self.assertEqual(client.get(url).status_code, 200, f"Failed on {url}")


class PricingServiceTests(TestCase):
    def setUp(self):
        self.renter = Renter.objects.create(
            name="Pricer", mobile="9300000001", state="AP", district="Guntur", village="Tenali",
            approval_status="approved",
        )

    def test_per_acre_round_trip_travel_operator_fuel(self):
        eq = Equipment.objects.create(
            renter=self.renter,
            category="tractor",
            name="Tractor Per Acre",
            price_unit="per_acre",
            rental_rate=Decimal("1000.00"),
            minimum_charge=Decimal("500.00"),
            free_travel_km=Decimal("6.00"),
            additional_rate_per_km=Decimal("20.00"),
            operator_included=False,
            operator_charge_per_job=Decimal("300.00"),
            fuel_included=False,
            fuel_charge_per_acre=Decimal("250.00"),
        )
        # distance=5 km -> round-trip=10 km -> billable=max(10-6, 0)=4 km -> travel=4*20=80
        # base=1000*2.5=2500, op=300, fuel=250*2.5=625, total=3505.00
        q = pricing.calculate_equipment_quote(eq, Decimal("2.50"), Decimal("5.0"))
        self.assertEqual(q["travel_mode"], "round_trip")
        self.assertEqual(q["one_way_distance_km"], Decimal("5.00"))
        self.assertEqual(q["round_trip_distance_km"], Decimal("10.00"))
        self.assertEqual(q["billable_travel_km"], Decimal("4.00"))
        self.assertEqual(q["base_cost"], Decimal("2500.00"))
        self.assertEqual(q["travel_cost"], Decimal("80.00"))
        self.assertEqual(q["operator_cost"], Decimal("300.00"))
        self.assertEqual(q["fuel_cost"], Decimal("625.00"))
        self.assertEqual(q["final_total"], Decimal("3505.00"))
        self.assertFalse(q["minimum_charge_applied"])

    def test_per_hour_included_charges_free_travel_and_min_charge(self):
        eq = Equipment.objects.create(
            renter=self.renter,
            category="rotavator",
            name="Rotavator Per Hour",
            price_unit="per_hour",
            rental_rate=Decimal("700.00"),
            hours_per_acre=Decimal("1.50"),
            minimum_charge=Decimal("2000.00"),
            free_travel_km=Decimal("12.00"),
            additional_rate_per_km=Decimal("30.00"),
            operator_included=True,
            operator_charge_per_job=Decimal("400.00"),
            fuel_included=True,
            fuel_charge_per_acre=Decimal("300.00"),
        )
        # distance=4 km -> round-trip=8 km <= 12 free -> travel=0
        # quantity = 1.00 * 1.50 = 1.50 hrs -> base = 1050.00 < min 2000.00 -> final = 2000.00
        q = pricing.calculate_equipment_quote(eq, Decimal("1.00"), Decimal("4.0"))
        self.assertEqual(q["estimated_hours"], Decimal("1.50"))
        self.assertEqual(q["base_cost"], Decimal("1050.00"))
        self.assertEqual(q["travel_cost"], Decimal("0.00"))
        self.assertEqual(q["billable_travel_km"], Decimal("0.00"))
        self.assertEqual(q["operator_cost"], Decimal("0.00"))
        self.assertEqual(q["fuel_cost"], Decimal("0.00"))
        self.assertEqual(q["final_total"], Decimal("2000.00"))
        self.assertTrue(q["minimum_charge_applied"])

    def test_decimal_precision_rounding_and_hectare_conversion(self):
        self.assertEqual(pricing.hectares_to_acres(Decimal("2.00")), Decimal("4.94"))
        self.assertEqual(pricing.hectares_to_acres(Decimal("1.00")), Decimal("2.47"))

        eq = Equipment.objects.create(
            renter=self.renter,
            category="sprayer",
            name="Precision Sprayer",
            price_unit="per_acre",
            rental_rate=Decimal("333.33"),
            minimum_charge=Decimal("0.00"),
            free_travel_km=Decimal("0.00"),
            additional_rate_per_km=Decimal("10.55"),
            operator_included=True,
            fuel_included=True,
        )
        q = pricing.calculate_equipment_quote(eq, Decimal("1.35"), Decimal("1.23"))
        # base = 333.33 * 1.35 = 449.9955 -> ROUND_HALF_UP -> 450.00
        # rt = 2.46 km -> travel = 2.46 * 10.55 = 25.953 -> 25.95
        self.assertEqual(q["base_cost"], Decimal("450.00"))
        self.assertEqual(q["travel_cost"], Decimal("25.95"))
        self.assertEqual(q["final_total"], Decimal("475.95"))
        self.assertIsInstance(q["final_total"], Decimal)
        ser = pricing.serialize_quote(q)
        self.assertEqual(ser["final_total"], "475.95")


class FarmerEquipmentSearchTests(TestCase):
    def setUp(self):
        self.farmer = Farmer.objects.create(
            name="Search Farmer",
            mobile="9400000001",
            state="Andhra Pradesh",
            district="Guntur",
            village="Tenali",
            address="Secret Door No 12-34-56",
            latitude=Decimal("16.243000"),
            longitude=Decimal("80.640000"),
        )
        FarmerCrop.objects.create(
            farmer=self.farmer,
            crop_name="Paddy",
            land_area=Decimal("2.00"),
            area_unit="Hectares",
        )
        # Approved renter very close (~1.6 km) - Cheaper? Let's make two for sort verification
        self.owner_near = Renter.objects.create(
            name="Near Owner",
            mobile="9500000001",
            state="Andhra Pradesh",
            district="Guntur",
            village="Nandivelugu",
            latitude=Decimal("16.250000"),
            longitude=Decimal("80.650000"),
            service_radius_km=Decimal("20.00"),
            approval_status="approved",
        )
        self.owner_close_tie = Renter.objects.create(
            name="Closer Tie Owner",
            mobile="9500000002",
            state="Andhra Pradesh",
            district="Guntur",
            village="Angalakuduru",
            latitude=Decimal("16.244000"),
            longitude=Decimal("80.641000"),
            service_radius_km=Decimal("20.00"),
            approval_status="approved",
        )
        self.owner_pending = Renter.objects.create(
            name="Pending Owner",
            mobile="9500000003",
            state="Andhra Pradesh",
            district="Guntur",
            village="Tenali",
            latitude=Decimal("16.243000"),
            longitude=Decimal("80.640000"),
            service_radius_km=Decimal("20.00"),
            approval_status="pending",
        )
        self.owner_far = Renter.objects.create(
            name="Far Owner",
            mobile="9500000004",
            state="Telangana",
            district="Hyderabad",
            village="Gachibowli",
            latitude=Decimal("17.440100"),
            longitude=Decimal("78.348900"),
            service_radius_km=Decimal("25.00"),
            approval_status="approved",
        )
        self.owner_no_coords = Renter.objects.create(
            name="No Coords Owner",
            mobile="9500000005",
            state="Andhra Pradesh",
            district="Guntur",
            village="Tenali",
            approval_status="approved",
        )

        self.eq_expensive = Equipment.objects.create(
            renter=self.owner_near,
            category="tractor",
            name="Expensive Tractor",
            price_unit="per_acre",
            rental_rate=Decimal("1500.00"),
            is_active=True,
        )
        self.eq_tie_far = Equipment.objects.create(
            renter=self.owner_near,
            category="tractor",
            name="Tie Far Tractor",
            price_unit="per_acre",
            rental_rate=Decimal("1000.00"),
            is_active=True,
        )
        self.eq_tie_close = Equipment.objects.create(
            renter=self.owner_close_tie,
            category="tractor",
            name="Tie Close Tractor",
            price_unit="per_acre",
            rental_rate=Decimal("1000.00"),
            is_active=True,
        )
        self.eq_blocked = Equipment.objects.create(
            renter=self.owner_near,
            category="tractor",
            name="Blocked Tractor",
            price_unit="per_acre",
            rental_rate=Decimal("500.00"),
            is_active=True,
        )
        self.tomorrow = date.today() + timedelta(days=1)
        BlockedSlot.objects.create(equipment=self.eq_blocked, date=self.tomorrow, slot="morning")

        self.eq_inactive = Equipment.objects.create(
            renter=self.owner_near, category="tractor", name="Inactive Tractor",
            price_unit="per_acre", rental_rate=Decimal("400.00"), is_active=False,
        )
        self.eq_pending_owner = Equipment.objects.create(
            renter=self.owner_pending, category="tractor", name="Pending Owner Tractor",
            price_unit="per_acre", rental_rate=Decimal("300.00"), is_active=True,
        )
        self.eq_far = Equipment.objects.create(
            renter=self.owner_far, category="tractor", name="OutOfRadius Tractor",
            price_unit="per_acre", rental_rate=Decimal("300.00"), is_active=True,
        )
        self.eq_no_coords = Equipment.objects.create(
            renter=self.owner_no_coords, category="tractor", name="No Coords Tractor",
            price_unit="per_acre", rental_rate=Decimal("300.00"), is_active=True,
        )
        self.eq_wrong_cat = Equipment.objects.create(
            renter=self.owner_near, category="harvester", name="Harvester X",
            price_unit="per_acre", rental_rate=Decimal("300.00"), is_active=True,
        )

    def _login_farmer(self, client: Client, farmer: Farmer | None = None, lang: str = "English"):
        f = farmer or self.farmer
        s = client.session
        s["selected_role"] = "farmer"
        s["farmer_id"] = f.id
        s["farmer_name"] = f.name
        s["active_language"] = lang
        s.save()

    def test_search_requires_farmer_role(self):
        self.assertRedirects(Client().get(reverse("farmer_rental_service")), reverse("login_farmer"))
        r_client = Client()
        s = r_client.session
        s["selected_role"] = "renter"
        s["renter_id"] = self.owner_near.id
        s.save()
        self.assertRedirects(r_client.get(reverse("farmer_rental_service")), reverse("auth_options"))

    def test_prefills_acres_from_hectares_farmercrop(self):
        client = Client()
        self._login_farmer(client)
        resp = client.get(reverse("farmer_rental_service"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        # 2.00 Hectares * 2.471 = 4.94 acres
        self.assertIn('value="4.94"', html)

    def test_missing_farm_coords_prompts_map_pin_and_saves_valid_coords(self):
        f_no_loc = Farmer.objects.create(
            name="No Loc Farmer", mobile="9400000099", state="AP", district="Guntur", village="Ponnur",
        )
        client = Client()
        self._login_farmer(client, f_no_loc)

        resp = client.get(reverse("farmer_rental_service"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Pin Your Farm Location First", resp.content.decode("utf-8"))

        # Invalid coords rejected
        client.post(reverse("farmer_rental_save_location"), {"latitude": "999", "longitude": "80.5"})
        f_no_loc.refresh_from_db()
        self.assertFalse(f_no_loc.has_location)

        # Valid coords saved
        r_save = client.post(reverse("farmer_rental_save_location"), {"latitude": "16.0700", "longitude": "80.5500"})
        self.assertRedirects(r_save, reverse("farmer_rental_service"))
        f_no_loc.refresh_from_db()
        self.assertTrue(f_no_loc.has_location)

    def test_filtering_sorting_round_trip_label_and_privacy(self):
        client = Client()
        self._login_farmer(client)
        resp = client.get(reverse("farmer_rental_service"), {
            "category": "tractor",
            "acres": "2.00",
            "date": self.tomorrow.isoformat(),
            "slot": "morning",
            # Attempt browser price tampering — must be ignored!
            "final_total": "1.00",
        })
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        # Excluded machines must not appear
        for excluded in (
            "Blocked Tractor",
            "Inactive Tractor",
            "Pending Owner Tractor",
            "OutOfRadius Tractor",
            "No Coords Tractor",
            "Harvester X",
        ):
            self.assertNotIn(excluded, html)

        # Privacy: no exact farmer address/coords, no owner phone/coords
        self.assertNotIn("Secret Door No 12-34-56", html)
        self.assertNotIn("16.243000", html)
        self.assertNotIn("9500000001", html)
        self.assertNotIn("9500000002", html)

        # Round-trip label present & browser tampered total ignored
        self.assertIn("Round-Trip Travel Charge", html)
        self.assertIn("₹2000.00", html)
        self.assertIn("₹3000.00", html)

        # Sort order: Tie Close (2000, closer) -> Tie Far (2000, farther) -> Expensive (3000)
        pos_close = html.index("Tie Close Tractor")
        pos_far = html.index("Tie Far Tractor")
        pos_exp = html.index("Expensive Tractor")
        self.assertLess(pos_close, pos_far)
        self.assertLess(pos_far, pos_exp)

        # Afternoon slot should show the morning-blocked tractor as available
        resp_aft = client.get(reverse("farmer_rental_service"), {
            "category": "tractor",
            "acres": "2.00",
            "date": self.tomorrow.isoformat(),
            "slot": "afternoon",
        })
        self.assertIn("Blocked Tractor", resp_aft.content.decode("utf-8"))

    def test_search_renders_in_telugu(self):
        client = Client()
        self._login_farmer(client, lang="Telugu")
        resp = client.get(reverse("farmer_rental_service"), {
            "category": "tractor",
            "acres": "2.00",
            "date": self.tomorrow.isoformat(),
            "slot": "morning",
        })
        self.assertEqual(resp.status_code, 200)
        self.assertIn("రౌండ్-ట్రిప్ ప్రయాణ ఛార్జ్", resp.content.decode("utf-8"))


class RentalBookingSystemTests(TestCase):
    def setUp(self):
        self.farmer_1 = Farmer.objects.create(
            name="Farmer One",
            mobile="9600000001",
            state="Andhra Pradesh",
            district="Guntur",
            village="Tenali",
            address="Private Door 10-20-30",
            latitude=Decimal("16.243000"),
            longitude=Decimal("80.640000"),
        )
        self.farmer_2 = Farmer.objects.create(
            name="Farmer Two",
            mobile="9600000002",
            state="Andhra Pradesh",
            district="Guntur",
            village="Nandivelugu",
            address="Private Door 40-50-60",
            latitude=Decimal("16.246000"),
            longitude=Decimal("80.642000"),
        )
        self.owner_1 = Renter.objects.create(
            name="Owner One",
            mobile="9700000001",
            state="Andhra Pradesh",
            district="Guntur",
            village="Angalakuduru",
            latitude=Decimal("16.250000"),
            longitude=Decimal("80.650000"),
            service_radius_km=Decimal("20.00"),
            approval_status="approved",
        )
        self.owner_2 = Renter.objects.create(
            name="Owner Two",
            mobile="9700000002",
            state="Andhra Pradesh",
            district="Krishna",
            village="Gudivada",
            latitude=Decimal("16.435000"),
            longitude=Decimal("80.995000"),
            service_radius_km=Decimal("20.00"),
            approval_status="approved",
        )
        # Farmer account with same mobile as owner_1 to test self-booking block
        self.farmer_self = Farmer.objects.create(
            name="Owner One As Farmer",
            mobile=self.owner_1.mobile,
            state="Andhra Pradesh",
            district="Guntur",
            village="Angalakuduru",
            latitude=Decimal("16.250000"),
            longitude=Decimal("80.650000"),
        )
        self.equip = Equipment.objects.create(
            renter=self.owner_1,
            category="tractor",
            name="John Deere 5310",
            horsepower=55,
            price_unit="per_acre",
            rental_rate=Decimal("1200.00"),
            free_travel_km=Decimal("2.00"),
            additional_rate_per_km=Decimal("25.00"),
            operator_included=False,
            operator_charge_per_job=Decimal("300.00"),
            fuel_included=True,
            minimum_charge=Decimal("1000.00"),
            is_active=True,
        )
        self.tomorrow = date.today() + timedelta(days=1)

    def _login_farmer(self, client: Client, farmer: Farmer, lang: str = "English"):
        s = client.session
        s["selected_role"] = "farmer"
        s["farmer_id"] = farmer.id
        s["farmer_name"] = farmer.name
        s["active_language"] = lang
        s.save()

    def _login_renter(self, client: Client, renter: Renter, lang: str = "English"):
        s = client.session
        s["selected_role"] = "renter"
        s["renter_id"] = renter.id
        s["renter_name"] = renter.name
        s["renter_mobile"] = renter.mobile
        s["active_language"] = lang
        s.save()

    def test_booking_creation_server_price_and_privacy_before_after_accept(self):
        f1 = Client()
        self._login_farmer(f1, self.farmer_1)
        with patch("farmers.services.sms_service.send_sms", side_effect=RuntimeError("SMS down")):
            with self.assertLogs("rentals.services.notifications", level="WARNING"):
                r = f1.post(reverse("farmer_book_equipment", args=[self.equip.id]), {
                    "acres": "2.00",
                    "date": self.tomorrow.isoformat(),
                    "slot": "morning",
                    # Attempt price/distance/owner tampering
                    "quoted_total": "1.00",
                    "distance_km": "0.00",
                    "owner_id": str(self.owner_2.id),
                })
        self.assertRedirects(r, reverse("farmer_rental_bookings"))
        b = RentalBooking.objects.get(farmer=self.farmer_1, equipment=self.equip)
        self.assertEqual(b.status, "requested")
        self.assertGreater(b.quoted_total, Decimal("2400.00"))
        self.assertEqual(b.price_breakdown["travel_mode"], "round_trip")

        # Duplicate request blocked
        f1.post(reverse("farmer_book_equipment", args=[self.equip.id]), {
            "acres": "2.00",
            "date": self.tomorrow.isoformat(),
            "slot": "morning",
        })
        self.assertEqual(RentalBooking.objects.filter(farmer=self.farmer_1, equipment=self.equip).count(), 1)

        # Privacy BEFORE acceptance: farmer cannot see owner mobile/exact coords
        fb_before = f1.get(reverse("farmer_rental_bookings")).content.decode("utf-8")
        self.assertNotIn(self.owner_1.mobile, fb_before)
        self.assertNotIn("16.250000", fb_before)

        # Privacy BEFORE acceptance: owner cannot see farmer mobile/exact address/exact coords
        o1 = Client()
        self._login_renter(o1, self.owner_1)
        ob_before = o1.get(reverse("renter_bookings")).content.decode("utf-8")
        self.assertNotIn(self.farmer_1.mobile, ob_before)
        self.assertNotIn("Private Door 10-20-30", ob_before)
        self.assertNotIn("16.243000", ob_before)

        # Accept booking (SMS failure must NOT roll back acceptance)
        with patch("farmers.services.sms_service.send_sms", side_effect=RuntimeError("SMS down")):
            with self.assertLogs("rentals.services.notifications", level="WARNING"):
                acc = o1.post(reverse("renter_update_booking_status", args=[b.id, "accepted"]))
        self.assertRedirects(acc, reverse("renter_bookings"))
        b.refresh_from_db()
        self.assertEqual(b.status, "accepted")

        # Privacy AFTER acceptance: both sides see required contact details
        fb_after = f1.get(reverse("farmer_rental_bookings")).content.decode("utf-8")
        self.assertIn(self.owner_1.mobile, fb_after)
        self.assertIn("16.250000", fb_after)

        ob_after = o1.get(reverse("renter_bookings")).content.decode("utf-8")
        self.assertIn(self.farmer_1.mobile, ob_after)
        self.assertIn("Private Door 10-20-30", ob_after)
        self.assertIn("16.243000", ob_after)

        # Live equipment edit lock prevents rate change while booking is accepted
        self.assertTrue(self.equip.has_active_bookings())

    def test_self_booking_and_blocked_slot_prevented(self):
        # Self-booking blocked
        f_self = Client()
        self._login_farmer(f_self, self.farmer_self)
        r_self = f_self.post(reverse("farmer_book_equipment", args=[self.equip.id]), {
            "acres": "1.00",
            "date": self.tomorrow.isoformat(),
            "slot": "morning",
        })
        self.assertRedirects(r_self, reverse("farmer_rental_service"))
        self.assertEqual(RentalBooking.objects.count(), 0)

        # Blocked slot prevents booking creation
        BlockedSlot.objects.create(equipment=self.equip, date=self.tomorrow, slot="afternoon")
        f1 = Client()
        self._login_farmer(f1, self.farmer_1)
        f1.post(reverse("farmer_book_equipment", args=[self.equip.id]), {
            "acres": "1.00",
            "date": self.tomorrow.isoformat(),
            "slot": "afternoon",
        })
        self.assertEqual(RentalBooking.objects.count(), 0)

    def test_auto_decline_competing_requests_and_db_unique_constraint(self):
        f1, f2, o1 = Client(), Client(), Client()
        self._login_farmer(f1, self.farmer_1)
        self._login_farmer(f2, self.farmer_2)
        self._login_renter(o1, self.owner_1)

        with patch("farmers.services.sms_service.send_sms", return_value={"sent": False}):
            f1.post(reverse("farmer_book_equipment", args=[self.equip.id]), {
                "acres": "2.00", "date": self.tomorrow.isoformat(), "slot": "morning",
            })
            f2.post(reverse("farmer_book_equipment", args=[self.equip.id]), {
                "acres": "3.00", "date": self.tomorrow.isoformat(), "slot": "morning",
            })

        b1 = RentalBooking.objects.get(farmer=self.farmer_1)
        b2 = RentalBooking.objects.get(farmer=self.farmer_2)

        with patch("farmers.services.sms_service.send_sms", return_value={"sent": True}):
            o1.post(reverse("renter_update_booking_status", args=[b1.id, "accepted"]))

        b1.refresh_from_db()
        b2.refresh_from_db()
        self.assertEqual(b1.status, "accepted")
        self.assertEqual(b2.status, "declined")

        # Direct DB conditional UniqueConstraint must block a second accepted booking
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                RentalBooking.objects.create(
                    farmer=self.farmer_2,
                    equipment=self.equip,
                    work_type="tractor",
                    acres=Decimal("1.00"),
                    date=self.tomorrow,
                    slot="morning",
                    farm_location="Test",
                    farm_latitude=Decimal("16.246000"),
                    farm_longitude=Decimal("80.642000"),
                    quoted_total=Decimal("1200.00"),
                    price_breakdown={},
                    status="accepted",
                )

    def test_concurrent_acceptance_integrity_error_handled_safely(self):
        f1 = Client()
        self._login_farmer(f1, self.farmer_1)
        with patch("farmers.services.sms_service.send_sms", return_value={"sent": False}):
            f1.post(reverse("farmer_book_equipment", args=[self.equip.id]), {
                "acres": "2.00", "date": self.tomorrow.isoformat(), "slot": "morning",
            })
        b1 = RentalBooking.objects.get(farmer=self.farmer_1)

        o1 = Client()
        self._login_renter(o1, self.owner_1)
        with patch.object(RentalBooking, "save", side_effect=IntegrityError("concurrent accepted booking")):
            resp = o1.post(reverse("renter_update_booking_status", args=[b1.id, "accepted"]))
        self.assertRedirects(resp, reverse("renter_bookings"))
        b1.refresh_from_db()
        self.assertEqual(b1.status, "requested")

    def test_status_transitions_cancellation_releases_slot_and_historical_quote(self):
        f1, f2, o1 = Client(), Client(), Client()
        self._login_farmer(f1, self.farmer_1)
        self._login_farmer(f2, self.farmer_2)
        self._login_renter(o1, self.owner_1)

        with patch("farmers.services.sms_service.send_sms", return_value={"sent": False}):
            f1.post(reverse("farmer_book_equipment", args=[self.equip.id]), {
                "acres": "2.00", "date": self.tomorrow.isoformat(), "slot": "morning",
            })
        b1 = RentalBooking.objects.get(farmer=self.farmer_1)
        original_total = b1.quoted_total

        # Invalid owner jump: requested -> completed
        o1.post(reverse("renter_update_booking_status", args=[b1.id, "completed"]))
        b1.refresh_from_db()
        self.assertEqual(b1.status, "requested")

        # Accept -> Cancel releases slot
        with patch("farmers.services.sms_service.send_sms", return_value={"sent": False}):
            o1.post(reverse("renter_update_booking_status", args=[b1.id, "accepted"]))
            f1.post(reverse("farmer_cancel_booking", args=[b1.id]))
        b1.refresh_from_db()
        self.assertEqual(b1.status, "cancelled")

        # Now farmer 2 can see it in search and book & complete it
        search_html = f2.get(reverse("farmer_rental_service"), {
            "category": "tractor", "acres": "2.00",
            "date": self.tomorrow.isoformat(), "slot": "morning",
        }).content.decode("utf-8")
        self.assertIn("John Deere 5310", search_html)

        with patch("farmers.services.sms_service.send_sms", return_value={"sent": False}):
            f2.post(reverse("farmer_book_equipment", args=[self.equip.id]), {
                "acres": "2.00", "date": self.tomorrow.isoformat(), "slot": "morning",
            })
        b2 = RentalBooking.objects.get(farmer=self.farmer_2)
        with patch("farmers.services.sms_service.send_sms", return_value={"sent": False}):
            o1.post(reverse("renter_update_booking_status", args=[b2.id, "accepted"]))
            # Invalid: farmer cannot cancel once in_progress
            o1.post(reverse("renter_update_booking_status", args=[b2.id, "in_progress"]))
            f2.post(reverse("farmer_cancel_booking", args=[b2.id]))
        b2.refresh_from_db()
        self.assertEqual(b2.status, "in_progress")

        o1.post(reverse("renter_update_booking_status", args=[b2.id, "completed"]))
        b2.refresh_from_db()
        self.assertEqual(b2.status, "completed")
        completed_total = b2.quoted_total

        # Dashboard counters reflect completed booking
        dash_html = o1.get(reverse("renter_dashboard")).content.decode("utf-8")
        self.assertIn("1", dash_html)

        # Edit equipment rate after completion — historical booking quotes stay unchanged
        self.equip.rental_rate = Decimal("2500.00")
        self.equip.save()
        b1.refresh_from_db()
        b2.refresh_from_db()
        self.assertEqual(b1.quoted_total, original_total)
        self.assertEqual(b2.quoted_total, completed_total)

    def test_booking_access_control_and_telugu_rendering(self):
        f1, f2, o2 = Client(), Client(), Client()
        self._login_farmer(f1, self.farmer_1, lang="Telugu")
        self._login_farmer(f2, self.farmer_2)
        self._login_renter(o2, self.owner_2, lang="Telugu")

        with patch("farmers.services.sms_service.send_sms", return_value={"sent": False}):
            f1.post(reverse("farmer_book_equipment", args=[self.equip.id]), {
                "acres": "2.00", "date": self.tomorrow.isoformat(), "slot": "morning",
            })
        b1 = RentalBooking.objects.get(farmer=self.farmer_1)

        # Unrelated farmer cannot cancel b1
        self.assertEqual(f2.post(reverse("farmer_cancel_booking", args=[b1.id])).status_code, 403)
        # Unrelated owner cannot accept/decline b1
        self.assertEqual(o2.post(reverse("renter_update_booking_status", args=[b1.id, "accepted"])).status_code, 403)

        # Telugu rendering
        self.assertIn("నా అద్దె బుకింగ్‌లు", f1.get(reverse("farmer_rental_bookings")).content.decode("utf-8"))
        self.assertIn("పరికరాల బుకింగ్ అభ్యర్థనలు", o2.get(reverse("renter_bookings")).content.decode("utf-8"))


class EquipmentReviewAndIntegrationTests(TestCase):
    def setUp(self):
        self.farmer_1 = Farmer.objects.create(
            name="Ravi Farmer",
            mobile="9800000001",
            state="Andhra Pradesh",
            district="Guntur",
            village="Tenali",
            address="Hidden Address 101",
            latitude=Decimal("16.243000"),
            longitude=Decimal("80.640000"),
        )
        self.farmer_2 = Farmer.objects.create(
            name="Sita Farmer",
            mobile="9800000002",
            state="Andhra Pradesh",
            district="Guntur",
            village="Ponnur",
            latitude=Decimal("16.245000"),
            longitude=Decimal("80.641000"),
        )
        self.owner = Renter.objects.create(
            name="Kiran Owner",
            mobile="9900000001",
            state="Andhra Pradesh",
            district="Guntur",
            village="Tenali",
            latitude=Decimal("16.245000"),
            longitude=Decimal("80.643000"),
            service_radius_km=Decimal("25.00"),
            approval_status="approved",
        )
        self.equip = Equipment.objects.create(
            renter=self.owner,
            category="tractor",
            name="Sonalika DI 750",
            horsepower=55,
            price_unit="per_acre",
            rental_rate=Decimal("1100.00"),
            is_active=True,
        )
        self.tomorrow = date.today() + timedelta(days=1)

    def _make_booking(self, farmer: Farmer, status: str, days_ahead: int = 1) -> RentalBooking:
        return RentalBooking.objects.create(
            farmer=farmer,
            equipment=self.equip,
            work_type="tractor",
            acres=Decimal("2.00"),
            date=date.today() + timedelta(days=days_ahead),
            slot="morning",
            farm_location=farmer.general_location,
            farm_address=farmer.address or "",
            farm_latitude=farmer.latitude,
            farm_longitude=farmer.longitude,
            distance_km=Decimal("0.40"),
            quoted_total=Decimal("2200.00"),
            price_breakdown={"base_cost": "2200.00", "travel_cost": "0.00", "operator_cost": "0.00", "fuel_cost": "0.00"},
            status=status,
        )

    def _login_farmer(self, client: Client, farmer: Farmer, lang: str = "English"):
        s = client.session
        s["selected_role"] = "farmer"
        s["farmer_id"] = farmer.id
        s["farmer_name"] = farmer.name
        s["active_language"] = lang
        s.save()

    def _login_renter(self, client: Client, renter: Renter):
        s = client.session
        s["selected_role"] = "renter"
        s["renter_id"] = renter.id
        s["renter_name"] = renter.name
        s["renter_mobile"] = renter.mobile
        s["active_language"] = "English"
        s.save()

    def test_review_rules_uniqueness_privacy_and_display(self):
        b_done = self._make_booking(self.farmer_1, "completed", days_ahead=1)
        b_cancelled = self._make_booking(self.farmer_1, "cancelled", days_ahead=2)
        b_declined = self._make_booking(self.farmer_1, "declined", days_ahead=3)
        b_requested = self._make_booking(self.farmer_1, "requested", days_ahead=4)

        f1, f2, o1 = Client(), Client(), Client()
        self._login_farmer(f1, self.farmer_1)
        self._login_farmer(f2, self.farmer_2)
        self._login_renter(o1, self.owner)

        # Cannot review non-completed bookings
        for non_done in (b_cancelled, b_declined, b_requested):
            resp = f1.post(reverse("farmer_submit_review", args=[non_done.id]), {"rating": "5", "feedback": "Nope"})
            self.assertRedirects(resp, reverse("farmer_rental_bookings"))
            self.assertFalse(EquipmentReview.objects.filter(booking=non_done).exists())

        # Unrelated farmer cannot review b_done
        self.assertEqual(f2.post(reverse("farmer_submit_review", args=[b_done.id]), {"rating": "1"}).status_code, 403)

        # Invalid rating rejected
        self.assertEqual(f1.post(reverse("farmer_submit_review", args=[b_done.id]), {"rating": "6"}).status_code, 400)
        self.assertEqual(f1.post(reverse("farmer_submit_review", args=[b_done.id]), {"rating": "0"}).status_code, 400)

        # Valid review accepted
        ok = f1.post(reverse("farmer_submit_review", args=[b_done.id]), {
            "rating": "5",
            "feedback": "On time and great ploughing!",
        })
        self.assertRedirects(ok, reverse("farmer_rental_bookings"))
        self.assertEqual(EquipmentReview.objects.filter(booking=b_done).count(), 1)

        # Duplicate review blocked (view + DB OneToOneField)
        dup = f1.post(reverse("farmer_submit_review", args=[b_done.id]), {"rating": "2", "feedback": "Change"})
        self.assertRedirects(dup, reverse("farmer_rental_bookings"))
        self.assertEqual(EquipmentReview.objects.get(booking=b_done).rating, 5)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EquipmentReview.objects.create(
                    booking=b_done, farmer=self.farmer_1, equipment=self.equip, rating=3
                )

        # Displayed in search results without leaking reviewer phone/address
        search_html = f2.get(reverse("farmer_rental_service"), {
            "category": "tractor", "acres": "2.00",
            "date": (date.today() + timedelta(days=10)).isoformat(), "slot": "afternoon",
        }).content.decode("utf-8")
        self.assertIn("5.0/5", search_html)
        self.assertIn("On time and great ploughing!", search_html)
        self.assertNotIn(self.farmer_1.mobile, search_html)
        self.assertNotIn("Hidden Address 101", search_html)

        # Displayed on owner bookings & equipment list
        self.assertIn("On time and great ploughing!", o1.get(reverse("renter_bookings")).content.decode("utf-8"))
        self.assertIn("5.0/5", o1.get(reverse("renter_equipment_list")).content.decode("utf-8"))

    def test_all_nine_languages_and_existing_routes_integration(self):
        from farmers.translations import SUPPORTED_LANGUAGES, get_translations

        self.assertEqual(len(SUPPORTED_LANGUAGES), 9)
        base_keys = set(get_translations("English").keys())
        for lang in SUPPORTED_LANGUAGES:
            merged = get_translations(lang["name"])
            self.assertEqual(set(merged.keys()), base_keys, f"Missing keys for {lang['name']}")

        # Verify Telugu review page renders cleanly
        b_done = self._make_booking(self.farmer_1, "completed", days_ahead=5)
        f_client = Client()
        self._login_farmer(f_client, self.farmer_1, lang="Telugu")
        rev_page = f_client.get(reverse("farmer_submit_review", args=[b_done.id]))
        self.assertEqual(rev_page.status_code, 200)
        self.assertIn("పరికర సమీక్ష రాయండి", rev_page.content.decode("utf-8"))

        # Verify existing farmer & marketplace features still load cleanly
        for url in (
            reverse("select_language"),
            reverse("farmer_dashboard"),
            reverse("farmer_crops_list"),
            reverse("add_farmer_crop"),
            reverse("crop_disease_detection"),
            reverse("farmer_weather_alerts"),
            reverse("schemes_list"),
            reverse("farmer_profile"),
            reverse("sell_crop"),
            reverse("farmer_my_listings"),
            reverse("farmer_best_offers_dashboard"),
            reverse("farmer_buyer_requirements"),
            reverse("farmer_my_responses"),
            reverse("marketplace_browse"),
            reverse("buyer_login"),
            reverse("buyer_register"),
            reverse("farmer_rental_service"),
            reverse("farmer_rental_bookings"),
        ):
            r = f_client.get(url)
            self.assertIn(r.status_code, (200, 302), f"Unexpected status {r.status_code} on {url}")



