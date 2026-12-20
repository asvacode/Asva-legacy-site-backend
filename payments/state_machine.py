import logging

from django.utils import timezone

from .models import Order, Payment, TransitionRejection

logger = logging.getLogger(__name__)

ORDER_TRANSITIONS = {
    Order.Status.PENDING: {
        Order.Status.PROCESSING,
        Order.Status.CANCELLED,
        Order.Status.EXPIRED,
    },
    Order.Status.PROCESSING: {
        Order.Status.SUCCEEDED,
        Order.Status.PENDING,
        Order.Status.FAILED,
        Order.Status.CANCELLED,
    },
    Order.Status.SUCCEEDED: {
        Order.Status.PARTIALLY_REFUNDED,
        Order.Status.REFUNDED,
    },
    Order.Status.PARTIALLY_REFUNDED: {
        Order.Status.PARTIALLY_REFUNDED,
        Order.Status.REFUNDED,
    },
}

PAYMENT_TRANSITIONS = {
    Payment.Status.PENDING: {
        Payment.Status.PROCESSING,
        Payment.Status.CANCELLED,
    },
    Payment.Status.PROCESSING: {
        Payment.Status.SUCCEEDED,
        Payment.Status.FAILED,
    },
    Payment.Status.SUCCEEDED: {
        Payment.Status.REVERSED,
        Payment.Status.DISPUTED,
    },
    Payment.Status.DISPUTED: {
        Payment.Status.SUCCEEDED,
        Payment.Status.REVERSED,
    },
}


def _record_rejection(object_type, object_id, current_state, attempted_event):
    TransitionRejection.objects.create(
        object_type=object_type,
        object_id=str(object_id),
        current_state=current_state,
        attempted_event=str(attempted_event)[:128],
    )
    logger.warning(
        "Rejected %s transition for %s from %s on event %s",
        object_type,
        object_id,
        current_state,
        attempted_event,
    )


class OrderStateMachine:
    @staticmethod
    def transition_order(order: Order, target: Order.Status, event:str, paid_at=None):
        current = order.status
        if current == target:
            return False
        if target not in ORDER_TRANSITIONS.get(current, set()):
            _record_rejection("order", order.pk, current, event)
            return False

        update_fields = {"status": target, "updated_at": timezone.now()}
        if target == Order.Status.SUCCEEDED and order.paid_at is None:
            update_fields["paid_at"] = paid_at or timezone.now()
        updated = Order.objects.filter(pk=order.pk, status=current).update(
            **update_fields
        )
        if updated:
            order.refresh_from_db()
            return True

        # order.refresh_from_db()
        # if order.status != target:
        #     _record_rejection("order", order.pk, order.status, event)
        # return False


class PaymentStateMachine:
    @staticmethod
    def transition_payment(
        payment: Payment, target: Payment.Status, event
    ):
        current = payment.status
        if current == target:
            return False
        if target not in PAYMENT_TRANSITIONS.get(current, set()):
            _record_rejection("payment", payment.pk, current, event)
            return False

        update_fields = {"status": target, "updated_at": timezone.now()}
        if target == Payment.Status.SUCCEEDED and payment.paid_at is None:
            update_fields["paid_at"] = timezone.now()
        updated = Payment.objects.filter(pk=payment.pk, status=current).update(
            **update_fields
        )
        if updated:
            payment.refresh_from_db()
            return True

        payment.refresh_from_db()
        if payment.status != target:
            _record_rejection("payment", payment.pk, payment.status, event)
        return False