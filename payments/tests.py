import hashlib
import hmac
import json
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from . import services
from .models import (
    MAX_ORDER_ATTEMPTS,
    Order,
    Payment,
    ProcessedProviderEvent,
    TransitionRejection,
)

User = get_user_model()


class OrderCheckoutTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username="buyer", email="buyer@example.com", password="password"
        )

    def create_order(self, *, user=None, key="order-key", email="guest@example.com"):
        return services.create_order(
            user=user,
            guest_email=email if user is None else "",
            amount=Decimal("125.50"),
            currency="NGN",
            purpose=Order.Purpose.MEMBERSHIP,
            order_idem_key=key,
        )[0]

    @patch("payments.services.paystack_initialize")
    def test_guest_order_and_payment_initialization(self, initialize):
        initialize.return_value = {"access_code": "access-123"}
        response = self.client.post(
            "/api/payments/orders",
            {
                "amount": "125.50",
                "purpose": Order.Purpose.EVENT_TICKET,
                "idempotency_key": "guest-order-key",
                "guest_email": "guest@example.com",
            },
        )
        self.assertEqual(response.status_code, 201)
        order_id = response.data["order_id"]
        self.assertTrue(Order.objects.get(pk=order_id).guest_email)

        response = self.client.post(
            "/api/payments/initialize",
            {"order_id": order_id, "idempotency_key": "first-attempt"},
        )

        self.assertEqual(response.status_code, 201)
        payment = Payment.objects.get(pk=response.data["transaction_id"])
        initialize.assert_called_once_with(
            email="guest@example.com",
            amount=Decimal("125.50"),
            currency="NGN",
            reference=payment.reference,
            channels=None,
        )
        self.assertEqual(payment.status, Payment.Status.PROCESSING)
        self.assertEqual(payment.order.status, Order.Status.PROCESSING)

    def test_guest_order_requires_email(self):
        response = self.client.post(
            "/api/payments/orders",
            {
                "amount": "10.00",
                "purpose": Order.Purpose.EVENT_TICKET,
                "idempotency_key": "missing-email",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.exists())

    def test_authenticated_order_is_associated_to_user(self):
        self.client.force_authenticate(self.user)
        response = self.client.post(
            "/api/payments/orders",
            {
                "amount": "20.00",
                "purpose": Order.Purpose.DEV_CENTER_BOOKING,
                "idempotency_key": "user-order-key",
            },
        )
        self.assertEqual(response.status_code, 201)
        order = Order.objects.get(pk=response.data["order_id"])
        self.assertEqual(order.user, self.user)
        self.assertEqual(order.guest_email, "")

    def test_order_creation_is_idempotent_and_rejects_key_reuse(self):
        order = self.create_order()
        duplicate, created = services.create_order(
            user=None,
            guest_email="guest@example.com",
            amount=Decimal("125.50"),
            currency="NGN",
            purpose=Order.Purpose.MEMBERSHIP,
            order_idem_key="order-key",
        )
        self.assertFalse(created)
        self.assertEqual(duplicate.pk, order.pk)

        with self.assertRaises(services.PaymentError):
            services.create_order(
                user=None,
                guest_email="guest@example.com",
                amount=Decimal("10.00"),
                currency="NGN",
                purpose=Order.Purpose.MEMBERSHIP,
                order_idem_key="order-key",
            )

    @patch("payments.services.paystack_initialize", return_value={"access_code": "ok"})
    def test_payment_initialization_is_idempotent(self, initialize):
        order = self.create_order()
        first, created = services.initialize_payment(
            order_id=order.pk, idempotency_key="single-attempt"
        )
        duplicate, duplicate_created = services.initialize_payment(
            order_id=order.pk, idempotency_key="single-attempt"
        )

        self.assertTrue(created)
        self.assertFalse(duplicate_created)
        self.assertEqual(first.pk, duplicate.pk)
        self.assertEqual(Order.objects.get(pk=order.pk).retry_count, 1)
        initialize.assert_called_once()

    @patch("payments.services.paystack_initialize", return_value={"access_code": "ok"})
    def test_order_fails_after_fifth_failed_attempt(self, _initialize):
        order = self.create_order()

        for attempt in range(MAX_ORDER_ATTEMPTS):
            payment, _ = services.initialize_payment(
                order_id=order.pk,
                idempotency_key=f"attempt-{attempt}",
            )
            services.apply_provider_result(
                reference=payment.reference,
                provider_data={
                    "reference": payment.reference,
                    "status": "failed",
                },
                event_type="charge.failed",
            )
            order.refresh_from_db()
            expected = (
                Order.Status.FAILED
                if attempt == MAX_ORDER_ATTEMPTS - 1
                else Order.Status.PENDING
            )
            self.assertEqual(order.status, expected)
            self.assertEqual(order.retry_count, attempt + 1)

        with self.assertRaises(services.PaymentError):
            services.initialize_payment(
                order_id=order.pk,
                idempotency_key="attempt-after-limit",
            )

    @patch("payments.services.paystack_initialize", return_value={"access_code": "ok"})
    def test_stale_event_cannot_move_succeeded_payment_back(self, _initialize):
        order = self.create_order()
        payment, _ = services.initialize_payment(
            order_id=order.pk, idempotency_key="success-attempt"
        )
        success_payload = {
            "reference": payment.reference,
            "status": "success",
            "amount": 12550,
            "currency": "NGN",
            "id": 918273,
        }
        services.apply_provider_result(
            reference=payment.reference,
            provider_data=success_payload,
            event_type="charge.success",
        )
        services.apply_provider_result(
            reference=payment.reference,
            provider_data={**success_payload, "status": "failed"},
            event_type="charge.failed",
        )

        payment.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)
        self.assertEqual(order.status, Order.Status.SUCCEEDED)
        self.assertEqual(TransitionRejection.objects.count(), 1)

    @patch("payments.services.paystack_initialize", return_value={"access_code": "ok"})
    def test_dispute_and_reversal_follow_payment_transitions(self, _initialize):
        order = self.create_order()
        payment, _ = services.initialize_payment(
            order_id=order.pk, idempotency_key="disputed-attempt"
        )
        success_payload = {
            "reference": payment.reference,
            "status": "success",
            "amount": 12550,
            "currency": "NGN",
        }
        services.apply_provider_result(
            reference=payment.reference,
            provider_data=success_payload,
            event_type="charge.success",
        )
        services.apply_provider_result(
            reference=payment.reference,
            provider_data={**success_payload, "status": "disputed"},
            event_type="charge.dispute.create",
        )
        self.assertEqual(
            Payment.objects.get(pk=payment.pk).status,
            Payment.Status.DISPUTED,
        )

        services.apply_provider_result(
            reference=payment.reference,
            provider_data={**success_payload, "status": "reversed"},
            event_type="charge.dispute.resolve",
        )

        payment.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.REVERSED)
        self.assertEqual(order.status, Order.Status.REFUNDED)

    @patch("payments.services.paystack_initialize", return_value={"access_code": "ok"})
    def test_duplicate_provider_event_is_ignored(self, _initialize):
        order = self.create_order()
        payment, _ = services.initialize_payment(
            order_id=order.pk, idempotency_key="event-attempt"
        )
        payload = json.dumps(
            {
                "event": "charge.success",
                "data": {
                    "reference": payment.reference,
                    "status": "success",
                    "amount": 12550,
                    "currency": "NGN",
                    "id": 333444,
                },
            }
        ).encode()
        signature = hmac.new(
            b"webhook-secret", payload, hashlib.sha512
        ).hexdigest()
        with patch("payments.services.PAYSTACK_SECRET_KEY", "webhook-secret"):
            for _ in range(2):
                services.process_webhook(
                    raw_body=payload,
                    signature=signature,
                    payload=json.loads(payload),
                )

        self.assertEqual(ProcessedProviderEvent.objects.count(), 1)
        self.assertEqual(TransitionRejection.objects.count(), 0)
