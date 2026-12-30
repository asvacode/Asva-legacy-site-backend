from __future__ import annotations

import logging
from collections.abc import Callable
from decimal import Decimal
import uuid

from django.db import IntegrityError, transaction
from django.contrib.auth.models import User

from .models import MAX_ORDER_ATTEMPTS, Order, Payment, ProcessedProviderEvent
from .providers.base import ProviderResult
from .registry import get_handlers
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
    """Recalculate an order's state from the statuses and amounts of its payments."""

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
    """Apply an idempotent provider result to a payment and recalculate its order.

    Args:
        reference: The local payment reference used to identify the payment.
        provider_result: The normalized result returned by the payment provider.
        event_type: Optional provider event type used for state and rejection records.
        event_id: Optional provider event identifier used for idempotency.
        persist_transaction_id: Optional callback to persist the provider transaction ID.
    """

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
            payment.refresh_from_db()
        return payment


def mark_payment_succeeded(payment: Payment, result: ProviderResult) -> None:
    order = payment.order
    for handler in get_handlers(order.purpose):
        handler(order, payment, result)


def create_order(
    *,
    user: User | None=None,
    guest_email: str|None=None,
    amount: Decimal,
    currency: str="NGN",
    purpose: Order.Purpose,
    order_idem_key: str,
) -> tuple[Order, bool]:
    guest_email = (guest_email or "").strip().lower()
    currency = (currency or "NGN").upper()
    try:
        with transaction.atomic():
            order = Order.objects.create(
                user=user,
                guest_email=guest_email,
                amount=amount,
                currency=currency,
                purpose=purpose,
                idempotency_key=order_idem_key,
            )
        return order, True
    # some constraint has failed
    except IntegrityError:
        try:
            # check if the order already exists in the database
          order = Order.objects.get(idempotency_key=order_idem_key)
        except Order.DoesNotExist:
            raise PaymentError("Integrity Error when creating order", status_code=409)
        if (
            order.user_id != getattr(user, "id", None)
            or order.guest_email != guest_email
            or order.amount != amount
            or order.currency != currency
            or order.purpose != purpose
        ):
            raise PaymentError("Idempotency key already in use.", status_code=409, code="KEY_CONFLICT")
        return order, False


def _create_payment(*, order_id: str, payment_idem_key: str, description: str)->tuple[Payment, bool]:
    try:
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order_id)
            existing_payment = Payment.objects.filter(
                idempotency_key=payment_idem_key
            ).first()
            if existing_payment:
                # returns an existing payment, throws an error if th payment returned belongs to another order
                if existing_payment.order_id != order.pk:
                    raise PaymentError(
                        "Idempotency key already in use for another Order.", status_code=409, code="KEY_CONFLICT"
                    )
                return existing_payment, False

            if order.status != Order.Status.PENDING:
                raise PaymentError(
                    "This Order is ineligible for payments",
                    status_code=409,
                    code="INELIGIBLE"
                )
            if order.retry_count >= MAX_ORDER_ATTEMPTS:
                raise PaymentError(
                    "The max retry attempts for this order has been reached",
                    status_code=409,
                    code="EXHAUSTED"
                )
            if order.payments.filter(
                status__in=[
                    Payment.Status.PENDING,
                    Payment.Status.PROCESSING,
                ]
            ).exists():
                raise PaymentError(
                    "The payment is currently being processed", status_code=409, code="IN_FLIGHT"
                )

            payment = Payment.objects.create(
                order=order,
                amount=order.amount,
                currency=order.currency,
                status=Payment.Status.PENDING,
                idempotency_key=payment_idem_key,
                reference=uuid.uuid4().hex,
                description=description,
            )
            order.retry_count += 1
            order.save(update_fields=["retry_count", "updated_at"])
        return payment, True
    except Order.DoesNotExist as exc:
        raise PaymentError("Order not found.", status_code=404) from exc
    except IntegrityError as exc:
        try:
            payment = Payment.objects.get(idempotency_key=payment_idem_key)
        except Payment.DoesNotExist:
            raise PaymentError(
                "Integrity Error when creating payment", status_code=409
            ) from exc
        if payment.order_id != order_id:
            raise PaymentError("Idempotency key already in use.", status_code=409, code="IN_FLIGHT")
        return payment, False
