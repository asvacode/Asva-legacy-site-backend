from django.urls import path

from .views import (
    CreateOrderView,
    CreatePaymentClaimView,
    InitiatePaystackPayment,
    MyPaymentClaimsView,
    PaystackWebhooks,
    VerifyPaystackPayment,
)


urlpatterns = [
    path("claim", CreatePaymentClaimView.as_view(), name="payment-claim"),
    path("claims/me", MyPaymentClaimsView.as_view(), name="payment-claims-me"),
    path("orders", CreateOrderView.as_view(), name="order-create"),
    path("initialize", InitiatePaystackPayment.as_view(), name="payment-initialization"),
    path("webhooks", PaystackWebhooks.as_view(), name="paystack-webhooks"),
    path("verify", VerifyPaystackPayment.as_view(), name='verify-payment')
]
