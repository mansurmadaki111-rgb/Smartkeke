import hashlib
import hmac
import secrets

from django.db import models
from django.db.models import Q
from django.utils import timezone


def _generate_account_number():
    """Fake 10-digit account number (test version). Later: payment-provider virtual account."""
    while True:
        number = "".join(secrets.choice("0123456789") for _ in range(10))
        if not Student.objects.filter(account_number=number).exists():
            return number


class Student(models.Model):
    class Status(models.TextChoices):
        PENDING_CARD = "PENDING_CARD", "Pending card"
        ACTIVE = "ACTIVE", "Active"
        BLOCKED = "BLOCKED", "Blocked"

    student_id = models.CharField(max_length=30, unique=True)
    full_name = models.CharField(max_length=120)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING_CARD)
    account_number = models.CharField(max_length=10, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self.account_number:
            self.account_number = _generate_account_number()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.full_name} ({self.student_id})"


class Card(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        BLOCKED = "BLOCKED", "Blocked"

    uid = models.CharField(max_length=20, unique=True)
    student = models.OneToOneField(Student, on_delete=models.CASCADE, related_name="card")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    registered_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.uid


class Wallet(models.Model):
    student = models.OneToOneField(Student, on_delete=models.CASCADE, related_name="wallet")
    balance = models.PositiveBigIntegerField(default=0)

    def __str__(self):
        return f"{self.student} - NGN {self.balance}"


class Device(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Waiting for pairing"
        ACTIVE = "ACTIVE", "Active"
        DISABLED = "DISABLED", "Disabled"

    device_id = models.CharField(max_length=30, unique=True)
    key_hash = models.CharField(max_length=64, blank=True, default="")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    operator_name = models.CharField(max_length=120, blank=True)
    last_seen = models.DateTimeField(null=True, blank=True)

    @staticmethod
    def hash_key(raw_key):
        return hashlib.sha256(raw_key.encode()).hexdigest()

    def set_key(self, raw_key):
        self.key_hash = self.hash_key(raw_key)

    def check_key(self, raw_key):
        if not self.key_hash:          # not paired yet: no key can match
            return False
        return hmac.compare_digest(self.hash_key(raw_key or ""), self.key_hash)

    def __str__(self):
        return self.device_id


class PairingCode(models.Model):
    """Short one-time numeric code (8 digits) a terminal trades for its long device key."""

    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="pairing_codes")
    code_hash = models.CharField(max_length=64, db_index=True)   # the code itself is never stored
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @staticmethod
    def hash_code(code):
        return hashlib.sha256(("pair:" + code).encode()).hexdigest()


class RegistrationSession(models.Model):
    class Status(models.TextChoices):
        WAITING = "WAITING", "Waiting"
        DONE = "DONE", "Done"
        EXPIRED = "EXPIRED", "Expired"

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="sessions")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.WAITING)
    expires_at = models.DateTimeField()
    device = models.ForeignKey(Device, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def is_open(self):
        return self.status == self.Status.WAITING and self.expires_at > timezone.now()


class Transaction(models.Model):
    class Type(models.TextChoices):
        FUND = "FUND", "Fund"
        PAYMENT = "PAYMENT", "Payment"

    class Status(models.TextChoices):
        SUCCESS = "SUCCESS", "Success"
        FAILED = "FAILED", "Failed"

    reference = models.CharField(max_length=80, db_index=True, blank=True)
    type = models.CharField(max_length=10, choices=Type.choices)
    student = models.ForeignKey(Student, null=True, blank=True, on_delete=models.SET_NULL, related_name="transactions")
    device = models.ForeignKey(Device, null=True, blank=True, on_delete=models.SET_NULL)
    card_uid = models.CharField(max_length=20, blank=True)
    amount = models.BigIntegerField(default=0)
    balance_after = models.BigIntegerField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices)
    failure_reason = models.CharField(max_length=60, blank=True)
    response_snapshot = models.JSONField(null=True, blank=True)
    http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            # A reference can only succeed once. Failed attempts may reuse it.
            models.UniqueConstraint(
                fields=["reference"],
                condition=Q(status="SUCCESS"),
                name="unique_success_reference",
            ),
        ]

    def __str__(self):
        return f"{self.type} {self.amount} {self.status} {self.reference}"
