from django.shortcuts import get_object_or_404
from rest_framework import generics, permissions, status
from . import services
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import AdminNotification, Order, Payment, PaymentClaim
from .serializers import (
    AdminNotificationSerializer,
    OrderCreateSerializer,
    PaymentClaimCreateSerializer,
    PaymentClaimListSerializer,
    PaymentInitializeSerializer,
    OrderDetailSerializer
)


class CreatePaymentClaimView(generics.CreateAPIView):
    serializer_class = PaymentClaimCreateSerializer
    permission_classes = [permissions.AllowAny]  

    def perform_create(self, serializer):
        claim = serializer.save()
        AdminNotification.objects.create(
            type=AdminNotification.Type.PAYMENT_CLAIM_SUBMITTED,
            reference_code=claim.reference_code,
            claim=claim,
        )


class MyPaymentClaimsView(generics.ListAPIView):
    serializer_class = PaymentClaimListSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return PaymentClaim.objects.filter(user=self.request.user).order_by("-created_at")


class AdminPaymentClaimsView(generics.ListAPIView):
    serializer_class = PaymentClaimListSerializer
    permission_classes = [permissions.IsAdminUser]

    def get_queryset(self):
        return PaymentClaim.objects.all().order_by("-created_at")


class AdminConfirmPaymentView(APIView):
    permission_classes = [permissions.IsAdminUser]

    def post(self, request, pk, *args, **kwargs):
        claim = get_object_or_404(PaymentClaim, pk=pk)
        claim.status = PaymentClaim.Status.CONFIRMED
        claim.save(update_fields=["status", "updated_at"])

        # activate the user's account
        user = claim.user
        user.is_active = True
        user.save(update_fields=["is_active"])

        AdminNotification.objects.create(
            type=AdminNotification.Type.PAYMENT_CONFIRMED,
            reference_code=claim.reference_code,
            claim=claim,
        )
        return Response(status=status.HTTP_200_OK)


class AdminRejectPaymentView(APIView):
    permission_classes = [permissions.IsAdminUser]

    def post(self, request, pk, *args, **kwargs):
        claim = get_object_or_404(PaymentClaim, pk=pk)
        update_fields = ["status", "updated_at"]
        if "admin_note" in request.data:
            claim.admin_note = request.data.get("admin_note") or ""
            update_fields.append("admin_note")
        claim.status = PaymentClaim.Status.REJECTED
        claim.save(update_fields=update_fields)
        AdminNotification.objects.create(
            type=AdminNotification.Type.PAYMENT_REJECTED,
            reference_code=claim.reference_code,
            claim=claim,
        )
        return Response(status=status.HTTP_200_OK)


class AdminNotificationsView(generics.ListAPIView):
    serializer_class = AdminNotificationSerializer
    permission_classes = [permissions.IsAdminUser]

    def get_queryset(self):
        return AdminNotification.objects.order_by("-created_at")


class AdminNotificationReadView(APIView):
    permission_classes = [permissions.IsAdminUser]

    def post(self, request, pk, *args, **kwargs):
        notification = get_object_or_404(AdminNotification, pk=pk)
        notification.is_read = True
        notification.save(update_fields=["is_read"])
        return Response(status=status.HTTP_200_OK)
    
    
class CreateOrderView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        if (
            request.data.get("purpose") == Order.Purpose.MEMBERSHIP
            and not request.user.is_authenticated
        ):
            return Response(
                {"detail": "Authentication credentials were not provided."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        serializer = OrderCreateSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        order_data = serializer.validated_data
        is_membership = order_data["purpose"] == Order.Purpose.MEMBERSHIP
        user = (
            request.user
            if is_membership or request.user.is_authenticated
            else None
        )
        try:
            order, created = services.create_order(
                user=user,
                guest_email=(
                    order_data.get("guest_email", "")
                    if user is None and not is_membership
                    else ""
                ),
                amount=order_data["amount"],
                currency=order_data["currency"],
                purpose=order_data["purpose"],
                order_idem_key=order_data["idempotency_key"],
            )
        except services.PaymentError as e:
            return Response({"detail": e.message, **({"code": e.code} if e.code else {})}, status=e.status_code)
        return Response(
            {
                "order_id": str(order.id),
                "reference": str(order.id),
                "status": order.status,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

class RetrieveOrderView(generics.RetrieveAPIView):
    queryset=Order.objects.all()
    serializer_class = OrderDetailSerializer


class InitiatePaystackPayment(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = PaymentInitializeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            order = Order.objects.get(pk=data["order_id"])
        except Order.DoesNotExist:
            return Response({"detail": "Order not found."}, status=status.HTTP_404_NOT_FOUND)
        if order.user_id is not None and (
            not request.user.is_authenticated or order.user_id != request.user.id
        ):
            return Response(
                {"detail": "You cannot initialize payment for this order."},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            payment, created = services.initialize_payment(
                order_id=order.id,
                idempotency_key=data["idempotency_key"],
                description=data["description"],
                channels=data.get("channels"),
            )
        except services.PaymentError as e:
            return Response({"detail": e.message}, status=e.status_code)

        return Response(
            {
                "transaction_id": payment.id,
                "order_id": str(payment.order_id),
                "reference": payment.reference,
                "access_code": payment.paystack_access_code,
                "status": payment.status,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class VerifyPaystackPayment(APIView):
    permission_classes = [permissions.AllowAny]
    
    def post(self, request, *args, **kwargs):
        reference = request.data.get("reference")
        if not reference:
            return Response({
                "message": "Missing payment reference"
            }, status=status.HTTP_400_BAD_REQUEST)

        try:
            payment = Payment.objects.get(reference=reference)
        except Payment.DoesNotExist:
            return Response({
                "message": "Payment reference does not exist"
            }, status=status.HTTP_404_NOT_FOUND)

        if payment.status == Payment.Status.SUCCEEDED:
            return Response({
                "status": payment.status,
                "order_id": str(payment.order_id),
            }, status=status.HTTP_200_OK)
        
        try:
            payment = services.verify_payment(reference)
        except services.PaymentError as e:
            return Response({"detail": e.message}, status=e.status_code)
        
        return Response({
            "status": payment.status,
            "order_id": str(payment.order_id),
        }, status=status.HTTP_200_OK)
            
class PaystackWebhooks(APIView):
    permission_classes = [permissions.AllowAny]
    
    def post(self, request, *args, **kwargs):
        try:
            services.process_webhook(
                raw_body=request.body,
                signature=request.headers.get("x-paystack-signature", ""),
                payload=request.data,
            )
        except services.PaymentError as e:
            return Response({"detail": e.message}, status=e.status_code)
        return Response({"status": "ok"}, status=status.HTTP_200_OK)