import json
import threading
import unittest
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from . import services
from .models import Card, Device, RegistrationSession, Student, Transaction, Wallet

KEY = "test-device-key"
UID = "04A1B2C3"


class Base(TestCase):
    def setUp(self):
        self.device = Device(device_id="SK-001")
        self.device.set_key(KEY)
        self.device.save()
        self.c = Client()

    def post(self, path, payload, key=KEY):
        headers = {"HTTP_X_DEVICE_KEY": key} if key is not None else {}
        r = self.c.post(path, data=json.dumps(payload), content_type="application/json", **headers)
        return r.status_code, r.json()

    def scan(self, uid=UID, key=KEY, device_id="SK-001"):
        return self.post("/api/device/scan/", {"device_id": device_id, "card_uid": uid}, key)

    def pay(self, amount, ref, uid=UID, key=KEY, device_id="SK-001"):
        return self.post(
            "/api/device/pay/",
            {"device_id": device_id, "card_uid": uid, "amount": amount, "reference": ref},
            key,
        )

    def make_active_student(self, name="Mansur", sid="STU0001", uid=UID, funds=0):
        student, _ = services.create_student_with_session(name, sid)
        code, body = self.scan(uid)
        assert code == 201, body
        student.refresh_from_db()
        if funds:
            services.fund_student(student, funds)
        return student


class RegistrationTests(Base):
    def test_1_register_flow(self):
        student, session = services.create_student_with_session("Mansur", "STU0001")
        self.assertEqual(student.status, Student.Status.PENDING_CARD)
        self.assertEqual(len(student.account_number), 10)
        self.assertEqual(services.registration_status(student), "waiting")
        code, body = self.scan()
        self.assertEqual((code, body), (201, {"status": "registered", "student": "Mansur"}))
        student.refresh_from_db()
        self.assertEqual(student.status, Student.Status.ACTIVE)
        self.assertEqual(Wallet.objects.get(student=student).balance, 0)
        self.assertEqual(services.registration_status(student), "registered")

    def test_2_card_already_registered(self):
        self.make_active_student()
        services.create_student_with_session("Amina", "STU0002")
        code, body = self.scan()
        self.assertEqual((code, body["status"]), (409, "card_already_registered"))

    def test_3_no_pending_registration(self):
        code, body = self.scan()
        self.assertEqual((code, body["status"]), (409, "no_pending_registration"))

    def test_4_session_expires(self):
        student, session = services.create_student_with_session("Mansur", "STU0001")
        RegistrationSession.objects.filter(pk=session.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        code, body = self.scan()
        self.assertEqual((code, body["status"]), (409, "no_pending_registration"))
        self.assertEqual(services.registration_status(student), "expired")
        services.open_registration_session(student)  # "Start again" works
        self.assertEqual(self.scan()[0], 201)

    def test_duplicate_student_id(self):
        services.create_student_with_session("A", "STU1")
        with self.assertRaises(services.ServiceError):
            services.create_student_with_session("B", "STU1")

    def test_invalid_uid(self):
        code, body = self.scan(uid="zz!")
        self.assertEqual((code, body["status"]), (400, "invalid_card"))


class FundingTests(Base):
    def test_5_fund(self):
        student = self.make_active_student()
        self.assertEqual(services.fund_student(student, 2000), 2000)
        t = Transaction.objects.get(type="FUND")
        self.assertEqual((t.amount, t.balance_after, t.status), (2000, 2000, "SUCCESS"))

    def test_fund_rejects_bad_amounts(self):
        student = self.make_active_student()
        for bad in (0, -5, "100", 1.5, True, None, 10**9):
            with self.assertRaises(services.ServiceError):
                services.fund_student(student, bad)

    def test_fund_requires_registered_card(self):
        student, _ = services.create_student_with_session("X", "STU9")
        with self.assertRaises(services.ServiceError):
            services.fund_student(student, 100)


class PaymentTests(Base):
    def test_6_pay_success(self):
        self.make_active_student(funds=2000)
        code, body = self.pay(100, "SK-001-aa-1")
        self.assertEqual((code, body), (200, {"status": "success", "amount": 100, "balance": 1900}))

    def test_7_duplicate_reference_never_charges_twice(self):
        self.make_active_student(funds=2000)
        first = self.pay(100, "SK-001-aa-1")
        second = self.pay(100, "SK-001-aa-1")
        self.assertEqual(first, second)
        self.assertEqual(Wallet.objects.get().balance, 1900)
        self.assertEqual(Transaction.objects.filter(type="PAYMENT", status="SUCCESS").count(), 1)

    def test_8_insufficient_funds(self):
        self.make_active_student(funds=50)
        code, body = self.pay(100, "SK-001-aa-2")
        self.assertEqual((code, body), (402, {"status": "insufficient_funds", "balance": 50}))
        self.assertEqual(Wallet.objects.get().balance, 50)

    def test_failed_reference_can_be_retried_after_funding(self):
        student = self.make_active_student(funds=50)
        self.assertEqual(self.pay(100, "SK-001-aa-3")[0], 402)
        services.fund_student(student, 500)
        code, body = self.pay(100, "SK-001-aa-3")
        self.assertEqual((code, body["balance"]), (200, 450))

    def test_9_unknown_card(self):
        code, body = self.pay(100, "SK-001-aa-4", uid="DEADBEEF")
        self.assertEqual((code, body["status"]), (404, "card_not_registered"))

    def test_10_blocked_card(self):
        student = self.make_active_student(funds=500)
        services.toggle_card(student)
        code, body = self.pay(100, "SK-001-aa-5")
        self.assertEqual((code, body["status"]), (403, "card_blocked"))
        services.toggle_card(student)
        self.assertEqual(self.pay(100, "SK-001-aa-6")[0], 200)

    def test_student_inactive(self):
        student = self.make_active_student(funds=500)
        Student.objects.filter(pk=student.pk).update(status=Student.Status.BLOCKED)
        code, body = self.pay(100, "SK-001-aa-7")
        self.assertEqual((code, body["status"]), (403, "student_inactive"))

    def test_11_wrong_or_missing_key_and_disabled_device(self):
        self.make_active_student(funds=500)
        self.assertEqual(self.pay(100, "r1", key="wrong"), (401, {"status": "device_unauthorized"}))
        self.assertEqual(self.pay(100, "r2", key=None), (401, {"status": "device_unauthorized"}))
        self.assertEqual(self.pay(100, "r3", device_id="NOPE")[0], 401)
        self.assertEqual(self.scan(key="wrong")[0], 401)
        Device.objects.filter(pk=self.device.pk).update(status=Device.Status.DISABLED)
        self.assertEqual(self.pay(100, "r4"), (403, {"status": "device_inactive"}))
        self.assertEqual(Wallet.objects.get().balance, 500)

    def test_invalid_amounts(self):
        self.make_active_student(funds=9000)
        for i, bad in enumerate((0, -1, 5001, "100", 12.5, None, True)):
            code, body = self.pay(bad, f"bad-{i}")
            self.assertEqual((code, body["status"]), (400, "invalid_amount"), bad)
        self.assertEqual(Wallet.objects.get().balance, 9000)

    def test_missing_reference(self):
        self.make_active_student(funds=500)
        self.assertEqual(self.pay(100, "")[1]["status"], "invalid_reference")

    def test_last_seen_updates(self):
        self.pay(100, "x1", uid="DEADBEEF")
        self.device.refresh_from_db()
        self.assertIsNotNone(self.device.last_seen)

    def test_12a_cannot_overspend_sequentially(self):
        self.make_active_student(funds=150)
        results = [self.pay(100, f"SK-001-aa-{i}")[0] for i in range(3)]
        self.assertEqual(results, [200, 402, 402])
        self.assertEqual(Wallet.objects.get().balance, 50)

    def test_every_attempt_is_logged(self):
        self.make_active_student(funds=100)
        self.pay(100, "L1")
        self.pay(100, "L2")  # insufficient
        self.pay(100, "L3", uid="DEADBEEF")  # unknown card
        self.assertEqual(Transaction.objects.filter(type="PAYMENT").count(), 3)
        self.assertEqual(Transaction.objects.filter(type="PAYMENT", status="FAILED").count(), 2)


@unittest.skipIf(connection.vendor == "sqlite", "row locks need PostgreSQL; run tests with DATABASE_URL set")
class ConcurrencyTests(TransactionTestCase):
    def test_12b_parallel_payments_cannot_overspend(self):
        device = Device(device_id="SK-001")
        device.set_key(KEY)
        device.save()
        student, _ = services.create_student_with_session("Mansur", "STU1")
        services.register_card(device, UID)
        student.refresh_from_db()
        services.fund_student(student, 100)

        results = []

        def worker(i):
            from django.db import connection as conn
            try:
                results.append(services.process_payment(device, UID, 100, f"par-{i}")[0])
            finally:
                conn.close()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(results), [200, 402, 402, 402, 402])
        self.assertEqual(Wallet.objects.get().balance, 0)


class StaffTests(Base):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user("admin", password="pw12345")

    def test_staff_api_needs_login(self):
        self.assertIn(self.c.get("/api/students/").status_code, (401, 403))
        self.assertIn(self.c.get("/students/").status_code, (302,))

    def test_staff_json_flow(self):
        self.c.login(username="admin", password="pw12345")
        r = self.c.post("/api/students/", data=json.dumps({"full_name": "Mansur", "student_id": "STU1"}), content_type="application/json")
        self.assertEqual(r.status_code, 201)
        sid = r.json()["id"]
        self.assertEqual(r.json()["session_expires_in"], 120)
        self.assertEqual(self.c.get(f"/api/students/{sid}/registration-status/").json(), {"status": "waiting"})
        self.assertEqual(self.scan()[0], 201)
        self.assertEqual(self.c.get(f"/api/students/{sid}/registration-status/").json(), {"status": "registered"})
        r = self.c.post(f"/api/students/{sid}/fund/", data=json.dumps({"amount": 2000}), content_type="application/json")
        self.assertEqual(r.json(), {"status": "success", "balance": 2000})
        self.assertEqual(self.c.get(f"/api/students/{sid}/").json()["balance"], 2000)
        self.assertEqual(len(self.c.get(f"/api/transactions/?student={sid}").json()), 1)

    def test_pages_render(self):
        self.c.login(username="admin", password="pw12345")
        student = self.make_active_student(funds=300)
        for url in ("/students/", "/students/new/", "/transactions/", f"/students/{student.id}/register/"):
            self.assertEqual(self.c.get(url).status_code, 200, url)
        r = self.c.post("/students/new/", {"full_name": "Amina", "student_id": "STU2"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.c.post(f"/students/{student.id}/fund/", {"amount": "100"}).status_code, 302)
        self.assertEqual(Wallet.objects.get(student=student).balance, 400)
        self.c.post(f"/students/{student.id}/toggle-card/")
        self.assertEqual(Card.objects.get(student=student).status, "BLOCKED")


# ================================================================ device pairing
from django.core.cache import cache  # noqa: E402

from .models import PairingCode  # noqa: E402


class PairingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.c = Client()
        self.user = get_user_model().objects.create_user("admin", password="pw12345")

    def activate(self, code):
        r = self.c.post("/api/device/activate/", data=json.dumps({"pairing_code": code}), content_type="application/json")
        return r.status_code, r.json()

    def call(self, path, payload, key):
        r = self.c.post(path, data=json.dumps(payload), content_type="application/json", HTTP_X_DEVICE_KEY=key)
        return r.status_code, r.json()

    def test_create_device_is_pending_and_code_is_8_digits(self):
        device, code = services.create_device("Musa")
        self.assertEqual(device.status, Device.Status.PENDING)
        self.assertEqual(device.device_id, "SK-001")
        self.assertRegex(code, r"^\d{8}$")
        self.assertEqual(services.create_device("")[0].device_id, "SK-002")
        self.assertNotIn(code, PairingCode.objects.get(device=device).code_hash)   # stored hashed

    def test_pending_device_cannot_use_the_api(self):
        device, _ = services.create_device()
        for key in ("", "anything"):
            r = self.call("/api/device/pay/", {"device_id": device.device_id, "card_uid": UID, "amount": 100, "reference": "r"}, key)
            self.assertEqual(r, (401, {"status": "device_unauthorized"}))

    def test_activation_gives_key_that_works(self):
        device, code = services.create_device()
        status, body = self.activate(services.format_code(code))   # "1234 5678" with the space
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "activated")
        self.assertEqual(body["device_id"], device.device_id)
        self.assertGreaterEqual(len(body["device_key"]), 30)
        device.refresh_from_db()
        self.assertEqual(device.status, Device.Status.ACTIVE)
        # the new key authenticates a real request
        r = self.call("/api/device/scan/", {"device_id": device.device_id, "card_uid": UID}, body["device_key"])
        self.assertEqual(r[1]["status"], "no_pending_registration")   # authenticated, just nothing to register

    def test_code_works_only_once(self):
        _, code = services.create_device()
        self.assertEqual(self.activate(code)[0], 200)
        self.assertEqual(self.activate(code), (400, {"status": "invalid_code"}))

    def test_wrong_and_malformed_codes(self):
        services.create_device()
        for bad in ("00000000", "123", "abcdefgh", "", None, "123456789"):
            cache.clear()   # keep the throttle out of this test
            self.assertEqual(self.activate(bad), (400, {"status": "invalid_code"}), bad)

    def test_expired_code(self):
        _, code = services.create_device()
        PairingCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.activate(code), (400, {"status": "invalid_code"}))

    def test_new_code_cancels_old_unused_code(self):
        device, first = services.create_device()
        second = services.issue_pairing_code(device)
        self.assertEqual(self.activate(first)[0], 400)
        self.assertEqual(self.activate(second)[0], 200)

    def test_repair_replaces_the_key(self):
        device, code = services.create_device()
        old_key = self.activate(code)[1]["device_key"]
        new_code = services.issue_pairing_code(device)
        # until the new code is used, the old key still works
        self.assertEqual(self.call("/api/device/scan/", {"device_id": device.device_id, "card_uid": UID}, old_key)[0], 409)
        new_key = self.activate(new_code)[1]["device_key"]
        self.assertNotEqual(old_key, new_key)
        self.assertEqual(self.call("/api/device/scan/", {"device_id": device.device_id, "card_uid": UID}, old_key)[0], 401)
        self.assertEqual(self.call("/api/device/scan/", {"device_id": device.device_id, "card_uid": UID}, new_key)[0], 409)

    def test_disabled_device_stays_disabled_after_pairing(self):
        device, code = services.create_device()
        self.activate(code)
        services.toggle_device(device)
        device.refresh_from_db()
        self.assertEqual(device.status, Device.Status.DISABLED)
        key = self.activate(services.issue_pairing_code(device))[1]["device_key"]
        r = self.call("/api/device/scan/", {"device_id": device.device_id, "card_uid": UID}, key)
        self.assertEqual(r, (403, {"status": "device_inactive"}))

    def test_brute_force_is_throttled(self):
        _, code = services.create_device()
        wrong = "00000000" if code != "00000000" else "11111111"
        for _ in range(5):
            self.assertEqual(self.activate(wrong)[0], 400)
        # now even the CORRECT code is refused for this IP
        self.assertEqual(self.activate(code), (429, {"status": "too_many_attempts"}))

    def test_success_resets_failure_counter(self):
        _, code = services.create_device()
        for _ in range(3):
            self.activate("00000000")
        self.assertEqual(self.activate(code)[0], 200)
        _, code2 = services.create_device()
        for _ in range(4):
            self.activate("00000000")
        self.assertEqual(self.activate(code2)[0], 200)

    def test_staff_json_and_pages(self):
        self.c.login(username="admin", password="pw12345")
        r = self.c.post("/api/devices/", data=json.dumps({"operator_name": "Musa"}), content_type="application/json")
        self.assertEqual(r.status_code, 201)
        body = r.json()
        self.assertRegex(body["pairing_code"], r"^\d{8}$")
        self.assertEqual(self.activate(body["pairing_code"])[0], 200)
        r = self.c.post(f"/api/devices/{body['id']}/pairing-code/")
        self.assertRegex(r.json()["pairing_code"], r"^\d{8}$")
        self.assertEqual(len(self.c.get("/api/devices/").json()), 1)
        # website
        self.assertEqual(self.c.get("/devices/").status_code, 200)
        self.assertEqual(self.c.get("/devices/new/").status_code, 200)
        r = self.c.post("/devices/new/", {"operator_name": "Aisha"})
        self.assertContains(r, "Pair SK-002")
        pk = body["id"]
        self.assertContains(self.c.post(f"/devices/{pk}/pair/"), "Pair SK-001")
        self.assertEqual(self.c.post(f"/devices/{pk}/toggle/").status_code, 302)
        self.assertEqual(Device.objects.get(pk=pk).status, "DISABLED")

    def test_pairing_pages_need_login(self):
        self.assertEqual(self.c.get("/devices/").status_code, 302)
        self.assertEqual(self.c.post("/devices/new/", {}).status_code, 302)
