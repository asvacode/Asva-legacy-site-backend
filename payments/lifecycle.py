from __future__ import annotations

import logging
from collections.abc import Callable
from decimal import Decimal

from django.db import IntegrityError, transaction

from .models import MAX_ORDER_ATTEMPTS, Order, Payment, ProcessedProviderEvent
from .providers.base import ProviderResult
from .state_machine import (
    OrderStateMachine,
    PaymentStateMachine,
    _record_rejection,
)

logger = logging.getLogger(__name__)


class PaymentError(Exception):
    """Base error for payment problems. Views map status_code to the response."""

    def __init__(self, /, message, *, status_code=400, code: str | None = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


def recalculate_order(order: Order):
    order.refresh_from_db()
    payments = list(order.payments.values_list("status", "amount"))
    collected = sum(
        (
            amount
            for state, amount in payments
            if state
            in {
                Payment.Status.SUCCEEDED,
                Payment.Status.DISPUTED,
                Payment.Status.REVERSED,
            }
        ),
        Decimal("0.00"),
    )
    reversed_amount = sum(
        (
            amount
            for state, amount in payments
            if state == Payment.Status.REVERSED
        ),
        Decimal("0.00"),
    )
    if reversed_amount >= order.amount:
        target = Order.Status.REFUNDED
    elif collected >= order.amount:
        target = Order.Status.SUCCEEDED
    elif any(
        state in (Payment.Status.PENDING, Payment.Status.PROCESSING)
        for state, _amount in payments
    ):
        target = Order.Status.PROCESSING
    elif order.retry_count >= MAX_ORDER_ATTEMPTS:
        target = Order.Status.FAILED
    else:
        target = Order.Status.PENDING

    paid_at = None
    if target == Order.Status.SUCCEEDED:
        paid_at = (
            order.payments.filter(status=Payment.Status.SUCCEEDED)
            .order_by("paid_at")
            .values_list("paid_at", flat=True)
            .first()
        )
    OrderStateMachine.transition_order(
        order,
        target,
        f"transactions_derived:{target.lower()}",
        paid_at=paid_at,
    )
    return order


def apply_provider_result(
    *,
    reference: str,
    provider_result: ProviderResult,
    event_type: str | None = None,
    event_id: str | None = None,
    persist_transaction_id: Callable[[Payment, str], None] | None = None,
) -> Payment:
    if event_type is None:
        event_type = provider_result.event_type or "verification"
    if event_id is None:
        event_id = provider_result.event_id

    with transaction.atomic():
        try:
            payment = (
                Payment.objects.select_for_update()
                .select_related("order")
                .get(reference=reference)
            )
        except Payment.DoesNotExist as exc:
            raise PaymentError(
                "Unknown payment reference.", status_code=404
            ) from exc

        if event_id:
            try:
                with transaction.atomic():
                    ProcessedProviderEvent.objects.create(
                        event_id=event_id,
                        event_type=event_type,
                        payment=payment,
                    )
            except IntegrityError:
                return payment

        if provider_result.reference and provider_result.reference != payment.reference:
            _record_rejection(
                "payment",
                payment.pk,
                payment.status,
                f"{event_type}:reference_mismatch",
            )
            return payment

        target = provider_result.status
        if target is None:
            _record_rejection(
                "payment",
                payment.pk,
                payment.status,
                f"{event_type}:unknown_status",
            )
            return payment

        if target == Payment.Status.SUCCEEDED and (
            provider_result.amount != payment.amount
            or (provider_result.currency or "").upper() != payment.currency.upper()
        ):
            logger.error(
                "Payment mismatch for %s: expected %s %s, got %s %s",
                payment.reference,
                payment.amount,
                payment.currency,
                provider_result.amount,
                provider_result.currency,
            )
            raise PaymentError("Payment amount or currency mismatch.", status_code=409)

        if (
            provider_result.transaction_id is not None
            and persist_transaction_id is not None
        ):
            persist_transaction_id(payment, provider_result.transaction_id)
        if target == Payment.Status.SUCCEEDED and provider_result.paid_at is not None:
            payment.paid_at = provider_result.paid_at
            payment.save(update_fields=["paid_at", "updated_at"])

        changed = PaymentStateMachine.transition_payment(
            payment, target, event_type
        )
        if changed and target in {
            Payment.Status.SUCCEEDED,
            Payment.Status.FAILED,
            Payment.Status.CANCELLED,
            Payment.Status.REVERSED,
            Payment.Status.DISPUTED,
        }:
            order = Order.objects.select_for_update().get(pk=payment.order_id)
            recalculate_order(order)
        return payment
