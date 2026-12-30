from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

MAX_ORDER_ATTEMPTS = 5


class Order(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        PROCESSING = "PROCESSING", "Processing"
        SUCCEEDED = "SUCCEEDED", "Succeeded"
        PARTIALLY_REFUNDED = "PARTIALLY_REFUNDED", "Partially refunded"
        REFUNDED = "REFUNDED", "Refunded"
        FAILED = "FAILED", "Failed"
        CANCELLED = "CANCELLED", "Cancelled"
        EXPIRED = "EXPIRED", "Expired"

    class Purpose(models.TextChoices):
        MEMBERSHIP = "MEMBERSHIP", "Membership"
        DEV_CENTER_BOOKING = "DEV_CENTER_BOOKING", "Dev Center Booking"
        EVENT_TICKET = "EVENT_TICKET", "Event Ticket"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="orders",
        null=True,
        blank=True,
    )
    guest_email = models.EmailField(blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="NGN")
    status = models.CharField(
        max_length=32, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    purpose = models.CharField(max_length=32, choices=Purpose.choices)
    idempotency_key = models.CharField(max_length=250)
    retry_count = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    paid_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["idempotency_key"], condition=Q(status="PENDING"), name="idem_pending_status_unique_constraint"
            ),
            models.UniqueConstraint(
                fields=["idempotency_key"],
                condition=(
                    Q(status="SUCCEEDED")
                    | Q(status="REFUNDED")
                    | Q(status="PARTIALLY_REFUNDED")
                ),
                name="idem_succeeded_status_unique_constraint"
            ),
            models.CheckConstraint(
                condition=~Q(
                    purpose="MEMBERSHIP",
                    user__isnull=True,
                ),
                name="membership_order_requires_user",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.id} - {self.amount} {self.currency} ({self.status})"


class Payment(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        PROCESSING = "PROCESSING", "Processing"
        SUCCEEDED = "SUCCEEDED", "Succeeded"
        FAILED = "FAILED", "Failed"
        CANCELLED = "CANCELLED", "Cancelled"
        REVERSED = "REVERSED", "Reversed"
        DISPUTED = "DISPUTED", "Disputed"

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="payments", null=False)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="NGN")
    status = models.CharField(
        max_length=32, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    idempotency_key = models.CharField(max_length=250, unique=True)
    reference = models.CharField(max_length=128, unique=True)
    paystack_access_code = models.CharField(max_length=128, blank=True)
    paystack_transaction_id = models.CharField(max_length=128, blank=True, null=True)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    paid_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["order"],
                condition=Q(status="PENDING"),
                name="order_id_status_unqiue_constraint"
            )
        ]

    def __str__(self) -> str:
        return f"{self.reference} - {self.amount} {self.currency} ({self.status})"


class ProcessedProviderEvent(models.Model):
    event_id = models.CharField(max_length=255, unique=True)
    event_type = models.CharField(max_length=128)
    payment = models.ForeignKey(
        Payment,
        on_delete=models.SET_NULL,
        related_name="processed_events",
        null=True,
        blank=True,
    )
    received_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.event_type}: {self.event_id}"


class TransitionRejection(models.Model):
    object_type = models.CharField(max_length=32)
    object_id = models.CharField(max_length=64)
    current_state = models.CharField(max_length=32)
    attempted_event = models.CharField(max_length=128)
    occurred_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["object_type", "object_id"], name="transition_reject_object_idx"
            )
        ]


class PaymentClaim(models.Model):
    class Status(models.TextChoices):
        PENDING_REVIEW = "PENDING_REVIEW", "Pending review"
        CONFIRMED = "CONFIRMED", "Confirmed"
        REJECTED = "REJECTED", "Rejected"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="payment_claims",
    )
    reference_code = models.CharField(max_length=16, db_index=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.PENDING_REVIEW,
        db_index=True,
    )
    admin_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.reference_code} - {self.amount} ({self.status})"


class AdminNotification(models.Model):
    class Type(models.TextChoices):
        PAYMENT_CLAIM_SUBMITTED = "PAYMENT_CLAIM_SUBMITTED", "Payment claim submitted"
        PAYMENT_CONFIRMED = "PAYMENT_CONFIRMED", "Payment confirmed"
        PAYMENT_REJECTED = "PAYMENT_REJECTED", "Payment rejected"

    type = models.CharField(max_length=64, choices=Type.choices)
    reference_code = models.CharField(max_length=16, db_index=True)
    claim = models.ForeignKey(
        PaymentClaim, on_delete=models.CASCADE, related_name="notifications"
    )
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.type} - {self.reference_code}"
