from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from rest_framework import status as http
from rest_framework.authentication import BasicAuthentication, SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .models import Device, Student, Transaction
from .services import ServiceError, UID_PATTERN, normalise_uid


# ============================================================ device endpoints
def authenticate_device(request, device_id):
    """Returns (device, error_response). Key is compared against a stored hash."""
    device = Device.objects.filter(device_id=device_id).first()
    key = request.headers.get("X-Device-Key", "")
    if device is None or not device.check_key(key):
        return None, Response({"status": "device_unauthorized"}, status=401)
    device.last_seen = timezone.now()
    device.save(update_fields=["last_seen"])
    if device.status != Device.Status.ACTIVE:
        return None, Response({"status": "device_inactive"}, status=403)
    return device, None


class DeviceAPIView(APIView):
    authentication_classes = []   # devices use X-Device-Key, not sessions (so no CSRF)
    permission_classes = []


class ScanView(DeviceAPIView):
    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        device, error = authenticate_device(request, str(data.get("device_id", "")))
        if error:
            return error
        uid = normalise_uid(data.get("card_uid"))
        if not UID_PATTERN.match(uid):
            return Response({"status": "invalid_card"}, status=400)
        code, body = services.register_card(device, uid)
        return Response(body, status=code)


class ActivateView(DeviceAPIView):
    """Terminal trades the 8-digit pairing code for its device id + key. No key header needed."""

    def post(self, request):
        ip = request.META.get("REMOTE_ADDR", "?")
        fail_key = f"activate-fail:{ip}"
        if cache.get(fail_key, 0) >= settings.ACTIVATE_MAX_FAILURES:
            return Response({"status": "too_many_attempts"}, status=429)
        data = request.data if isinstance(request.data, dict) else {}
        code, body = services.activate_device(data.get("pairing_code"))
        if code == 200:
            cache.delete(fail_key)
        else:
            cache.set(fail_key, cache.get(fail_key, 0) + 1, settings.ACTIVATE_LOCK_SECONDS)
        return Response(body, status=code)


class PayView(DeviceAPIView):
    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        device, error = authenticate_device(request, str(data.get("device_id", "")))
        if error:
            return error

        amount = data.get("amount")
        if isinstance(amount, bool) or not isinstance(amount, int) or not (0 < amount <= settings.MAX_FARE):
            return Response({"status": "invalid_amount"}, status=400)

        reference = str(data.get("reference", "")).strip()
        if not reference or len(reference) > 80:
            return Response({"status": "invalid_reference"}, status=400)

        uid = normalise_uid(data.get("card_uid"))
        if not UID_PATTERN.match(uid):
            return Response({"status": "invalid_card"}, status=400)

        code, body = services.process_payment(device, uid, amount, reference)
        return Response(body, status=code)


# ============================================================== staff endpoints
def student_dict(s):
    card = getattr(s, "card", None)
    wallet = getattr(s, "wallet", None)
    return {
        "id": s.id,
        "student_id": s.student_id,
        "full_name": s.full_name,
        "status": s.status,
        "account_number": s.account_number,
        "card_uid": card.uid if card else None,
        "card_status": card.status if card else None,
        "balance": wallet.balance if wallet else 0,
        "created_at": s.created_at.isoformat(),
    }


def transaction_dict(t):
    return {
        "id": t.id,
        "reference": t.reference,
        "type": t.type,
        "student": t.student.full_name if t.student else None,
        "student_id": t.student.student_id if t.student else None,
        "device": t.device.device_id if t.device else None,
        "amount": t.amount,
        "balance_after": t.balance_after,
        "status": t.status,
        "failure_reason": t.failure_reason,
        "created_at": t.created_at.isoformat(),
    }


class StaffAPIView(APIView):
    # Session login (browser) or HTTP Basic (Postman/curl with the admin username + password)
    authentication_classes = [SessionAuthentication, BasicAuthentication]
    permission_classes = [IsAuthenticated]

    def handle_exception(self, exc):
        if isinstance(exc, ServiceError):
            return Response({"status": exc.code}, status=exc.http_status)
        return super().handle_exception(exc)


def _students():
    return Student.objects.select_related("card", "wallet").order_by("-created_at")


class StudentListCreate(StaffAPIView):
    def get(self, request):
        return Response([student_dict(s) for s in _students()])

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        student, _session = services.create_student_with_session(
            data.get("full_name"), data.get("student_id")
        )
        return Response(
            {
                "id": student.id,
                "student_id": student.student_id,
                "status": student.status,
                "session_expires_in": settings.REGISTRATION_WINDOW_SECONDS,
            },
            status=201,
        )


class StudentDetail(StaffAPIView):
    def get(self, request, pk):
        student = _students().filter(pk=pk).first()
        if student is None:
            return Response({"status": "not_found"}, status=404)
        return Response(student_dict(student))


class RegistrationStatus(StaffAPIView):
    def get(self, request, pk):
        student = Student.objects.filter(pk=pk).first()
        if student is None:
            return Response({"status": "not_found"}, status=404)
        return Response({"status": services.registration_status(student)})


class FundView(StaffAPIView):
    def post(self, request, pk):
        student = Student.objects.filter(pk=pk).first()
        if student is None:
            return Response({"status": "not_found"}, status=404)
        data = request.data if isinstance(request.data, dict) else {}
        balance = services.fund_student(student, data.get("amount"))
        return Response({"status": "success", "balance": balance})


class TransactionList(StaffAPIView):
    def get(self, request):
        qs = Transaction.objects.select_related("student", "device")
        student = request.query_params.get("student")
        if student and student.isdigit():
            qs = qs.filter(student_id=int(student))
        return Response([transaction_dict(t) for t in qs[:200]])


class DeviceListCreate(StaffAPIView):
    def get(self, request):
        return Response(
            [
                {
                    "id": d.id,
                    "device_id": d.device_id,
                    "operator_name": d.operator_name,
                    "status": d.status,
                    "last_seen": d.last_seen.isoformat() if d.last_seen else None,
                }
                for d in Device.objects.order_by("device_id")
            ]
        )

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        device, code = services.create_device(data.get("operator_name", ""))
        return Response(
            {
                "id": device.id,
                "device_id": device.device_id,
                "status": device.status,
                "pairing_code": code,
                "expires_in_minutes": settings.PAIRING_CODE_MINUTES,
            },
            status=201,
        )


class DevicePairingCode(StaffAPIView):
    def post(self, request, pk):
        device = Device.objects.filter(pk=pk).first()
        if device is None:
            return Response({"status": "not_found"}, status=404)
        code = services.issue_pairing_code(device)
        return Response({"device_id": device.device_id, "pairing_code": code, "expires_in_minutes": settings.PAIRING_CODE_MINUTES})
