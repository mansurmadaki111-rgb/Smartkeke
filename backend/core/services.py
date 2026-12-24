"""Business logic. Views stay thin; everything that touches money lives here."""
import re
import secrets
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Card, Device, PairingCode, RegistrationSession, Student, Transaction, Wallet

UID_PATTERN = re.compile(r"^[0-9A-F]{4,20}$")


class ServiceError(Exception):
    """Raised for staff-side problems. `code` becomes the JSON `status`."""

    def __init__(self, code, http_status=400):
        super().__init__(code)
        self.code = code
        self.http_status = http_status


def normalise_uid(raw):
    return str(raw or "").strip().replace(":", "").replace(" ", "").upper()


# ---------------------------------------------------------------- registration
def open_registration_session(student):
    if student.status != Student.Status.PENDING_CARD:
        raise ServiceError("student_not_pending", 409)
    RegistrationSession.objects.filter(
        student=student, status=RegistrationSession.Status.WAITING
    ).update(status=RegistrationSession.Status.EXPIRED)
    return RegistrationSession.objects.create(
        student=student,
        expires_at=timezone.now() + timedelta(seconds=settings.REGISTRATION_WINDOW_SECONDS),
    )


def create_student_with_session(full_name, student_id):
    full_name = (full_name or "").strip()
    student_id = (student_id or "").strip()
    if not full_name or not student_id or len(student_id) > 30 or len(full_name) > 120:
        raise ServiceError("invalid_input", 400)
    if Student.objects.filter(student_id=student_id).exists():
        raise ServiceError("duplicate_student_id", 409)
    with transaction.atomic():
        student = Student.objects.create(full_name=full_name, student_id=student_id)
        session = open_registration_session(student)
    return student, session


def registration_status(student):
    """Returns 'registered', 'waiting' or 'expired' (used by the polling page)."""
    student.refresh_from_db()
    if student.status != Student.Status.PENDING_CARD:
        return "registered"
    session = student.sessions.order_by("-created_at").first()
    if session and session.is_open:
        return "waiting"
    if session and session.status == RegistrationSession.Status.WAITING:
        session.status = RegistrationSession.Status.EXPIRED
        session.save(update_fields=["status"])
    return "expired"


def register_card(device, uid):
    """Called by the terminal. Returns (http_status, body)."""
    with transaction.atomic():
        if Card.objects.filter(uid=uid).exists():
            return 409, {"status": "card_already_registered"}
        session = (
            RegistrationSession.objects.select_for_update()
            .filter(status=RegistrationSession.Status.WAITING, expires_at__gt=timezone.now())
            .order_by("-created_at")
            .first()
        )
        if session is None:
            return 409, {"status": "no_pending_registration"}
        student = Student.objects.get(pk=session.student_id)
        Card.objects.create(uid=uid, student=student)
        student.status = Student.Status.ACTIVE
        student.save(update_fields=["status"])
        Wallet.objects.get_or_create(student=student)
        session.status = RegistrationSession.Status.DONE
        session.device = device
        session.save(update_fields=["status", "device"])
        RegistrationSession.objects.filter(
            student=student, status=RegistrationSession.Status.WAITING
        ).update(status=RegistrationSession.Status.EXPIRED)
        return 201, {"status": "registered", "student": student.full_name}


# ---------------------------------------------------------------------- funding
def fund_student(student, amount):
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0 or amount > settings.MAX_FUND:
        raise ServiceError("invalid_amount", 400)
    with transaction.atomic():
        student = Student.objects.get(pk=student.pk)
        if student.status != Student.Status.ACTIVE:
            raise ServiceError("student_not_active", 409)
        wallet = Wallet.objects.select_for_update().get(student=student)
        wallet.balance += amount
        wallet.save(update_fields=["balance"])
        Transaction.objects.create(
            reference="FUND-" + uuid4().hex,
            type=Transaction.Type.FUND,
            student=student,
            amount=amount,
            balance_after=wallet.balance,
            status=Transaction.Status.SUCCESS,
            response_snapshot={"status": "success", "balance": wallet.balance},
            http_status=200,
        )
    return wallet.balance


def toggle_card(student):
    card = getattr(student, "card", None)
    if card is None:
        raise ServiceError("no_card", 409)
    card.status = Card.Status.BLOCKED if card.status == Card.Status.ACTIVE else Card.Status.ACTIVE
    card.save(update_fields=["status"])
    return card.status


# ---------------------------------------------------------------------- payment
def _prior_success(reference):
    return Transaction.objects.filter(
        reference=reference,
        type=Transaction.Type.PAYMENT,
        status=Transaction.Status.SUCCESS,
    ).first()


def _decline(device, student, uid, amount, reference, http_status, body, reason):
    Transaction.objects.create(
        reference=reference,
        type=Transaction.Type.PAYMENT,
        student=student,
        device=device,
        card_uid=uid,
        amount=amount,
        balance_after=body.get("balance"),
        status=Transaction.Status.FAILED,
        failure_reason=reason,
        response_snapshot=body,
        http_status=http_status,
    )
    return http_status, body


def _pay_atomic(device, uid, amount, reference):
    card = Card.objects.select_related("student").filter(uid=uid).first()
    if card is None:
        return _decline(device, None, uid, amount, reference, 404, {"status": "card_not_registered"}, "card_not_registered")
    student = card.student
    if card.status != Card.Status.ACTIVE:
        return _decline(device, student, uid, amount, reference, 403, {"status": "card_blocked"}, "card_blocked")
    if student.status != Student.Status.ACTIVE:
        return _decline(device, student, uid, amount, reference, 403, {"status": "student_inactive"}, "student_inactive")

    wallet = Wallet.objects.select_for_update().get(student=student)
    if wallet.balance < amount:
        body = {"status": "insufficient_funds", "balance": wallet.balance}
        return _decline(device, student, uid, amount, reference, 402, body, "insufficient_funds")

    wallet.balance -= amount
    wallet.save(update_fields=["balance"])
    body = {"status": "success", "amount": amount, "balance": wallet.balance}
    Transaction.objects.create(
        reference=reference,
        type=Transaction.Type.PAYMENT,
        student=student,
        device=device,
        card_uid=uid,
        amount=amount,
        balance_after=wallet.balance,
        status=Transaction.Status.SUCCESS,
        response_snapshot=body,
        http_status=200,
    )
    return 200, body


def process_payment(device, uid, amount, reference):
    """Called by the terminal. Returns (http_status, body). Never charges one reference twice."""
    prior = _prior_success(reference)
    if prior:
        return prior.http_status, prior.response_snapshot
    try:
        with transaction.atomic():
            return _pay_atomic(device, uid, amount, reference)
    except IntegrityError:
        # Two identical requests raced; the other one won. Return its result.
        prior = _prior_success(reference)
        if prior:
            return prior.http_status, prior.response_snapshot
        raise


# -------------------------------------------------------------- device pairing
def format_code(code):
    return f"{code[:4]} {code[4:]}"


def _next_device_id():
    n = Device.objects.count() + 1
    while Device.objects.filter(device_id=f"SK-{n:03d}").exists():
        n += 1
    return f"SK-{n:03d}"


def issue_pairing_code(device):
    """New 8-digit code for a device. Older unused codes of that device stop working."""
    now = timezone.now()
    PairingCode.objects.filter(device=device, used_at__isnull=True).update(expires_at=now)
    while True:
        code = f"{secrets.randbelow(10 ** 8):08d}"
        digest = PairingCode.hash_code(code)
        clash = PairingCode.objects.filter(code_hash=digest, used_at__isnull=True, expires_at__gt=now)
        if not clash.exists():
            break
    PairingCode.objects.create(
        device=device,
        code_hash=digest,
        expires_at=now + timedelta(minutes=settings.PAIRING_CODE_MINUTES),
    )
    return code


def create_device(operator_name=""):
    """Creates a device waiting for pairing. Returns (device, plain 8-digit code)."""
    with transaction.atomic():
        device = Device(
            device_id=_next_device_id(),
            operator_name=(operator_name or "").strip()[:120],
            status=Device.Status.PENDING,
        )
        device.save()
        code = issue_pairing_code(device)
    return device, code


def toggle_device(device):
    device.refresh_from_db()
    if device.status == Device.Status.ACTIVE:
        device.status = Device.Status.DISABLED
    elif device.status == Device.Status.DISABLED:
        device.status = Device.Status.ACTIVE
    else:
        raise ServiceError("device_not_paired", 409)
    device.save(update_fields=["status"])
    return device.status


def activate_device(raw_code):
    """Called by the terminal with the pairing code. Returns (http_status, body)."""
    code = re.sub(r"[\s-]", "", str(raw_code or ""))
    if not re.fullmatch(r"\d{8}", code):
        return 400, {"status": "invalid_code"}
    with transaction.atomic():
        pairing = (
            PairingCode.objects.select_for_update()
            .filter(
                code_hash=PairingCode.hash_code(code),
                used_at__isnull=True,
                expires_at__gt=timezone.now(),
            )
            .first()
        )
        if pairing is None:
            return 400, {"status": "invalid_code"}
        device = Device.objects.get(pk=pairing.device_id)
        key = secrets.token_urlsafe(24)           # the long secret; the human never types it
        device.set_key(key)
        if device.status == Device.Status.PENDING:
            device.status = Device.Status.ACTIVE
        device.save(update_fields=["key_hash", "status"])
        pairing.used_at = timezone.now()
        pairing.save(update_fields=["used_at"])
    return 200, {"status": "activated", "device_id": device.device_id, "device_key": key}
