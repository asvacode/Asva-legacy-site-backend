from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from .models import AdminNotification, Order, PaymentClaim


class OrderCreateSerializer(serializers.Serializer):
    amount = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=Decimal("0.01")
    )
    currency = serializers.CharField(max_length=3, default="NGN")
    purpose = serializers.ChoiceField(choices=Order.Purpose.choices)
    idempotency_key = serializers.CharField(max_length=250)
    guest_email = serializers.EmailField(required=False, allow_blank=True)

    def validate_currency(self, value):
        value = value.upper()
        if len(value) != 3 or not value.isalpha():
            raise serializers.ValidationError("Currency must be a three-letter code.")
        return value

    def validate(self, attrs):
        request = self.context["request"]
        if attrs["purpose"] == Order.Purpose.MEMBERSHIP:
            if "guest_email" in self.initial_data:
                raise serializers.ValidationError(
                    {"guest_email": "Membership orders cannot include guest_email."}
                )
            for field in ("user", "user_id"):
                if field in self.initial_data:
                    raise serializers.ValidationError(
                        {field: "Membership orders use the authenticated user."}
                    )
            return attrs

        if not request.user.is_authenticated and not attrs.get("guest_email"):
            raise serializers.ValidationError(
                {"guest_email": "Email is required for guest checkout."}
            )
        return attrs


class PaymentInitializeSerializer(serializers.Serializer):
    order_id = serializers.UUIDField()
    idempotency_key = serializers.CharField(max_length=250)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    channels = serializers.ListField(
        child=serializers.CharField(max_length=32), required=False
    )


class PaymentClaimCreateSerializer(serializers.ModelSerializer):
    reference_code = serializers.CharField(max_length=16)
    email = serializers.EmailField(write_only=True)

    class Meta:
        model = PaymentClaim
        fields = ["reference_code", "email", "amount"]

    def validate(self, attrs):
        reference_code = attrs.get("reference_code")
        email = attrs.get("email")

        # find user by reference code
        try:
            from accounts.models import UserProfile
            profile = UserProfile.objects.select_related("user").get(reference_code=reference_code)
        except UserProfile.DoesNotExist:
            raise serializers.ValidationError({"reference_code": "Invalid reference code."})

        # check email matches
        if profile.user.email.lower() != email.lower():
            raise serializers.ValidationError({"email": "Email does not match this reference code."})

        # prevent duplicate claims
        if PaymentClaim.objects.filter(reference_code=reference_code).exists():
            raise serializers.ValidationError({"reference_code": "A claim has already been submitted for this reference code."})

        attrs["user"] = profile.user
        return attrs

    def create(self, validated_data):
        validated_data.pop("email")
        user = validated_data.pop("user")
        return PaymentClaim.objects.create(
            user=user,
            status=PaymentClaim.Status.PENDING_REVIEW,
            **validated_data,
        )


class PaymentClaimListSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentClaim
        fields = ["id", "reference_code", "amount", "status", "admin_note", "created_at", "updated_at"]


class AdminNotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = AdminNotification
        fields = ["id", "type", "reference_code", "claim", "is_read", "created_at"]
        
class OrderDetailSerializer(serializers.ModelSerializer):
    class Meta:
        model = Order
        fields = ["id", "status", "amount", "currency", "purpose", "retry_count", "paid_at"]