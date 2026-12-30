from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"

    def ready(self):
        from payments.models import Order
        from payments.registry import register_handler

        from .handlers import handle_membership_payment

        register_handler(
            Order.Purpose.MEMBERSHIP,
            handle_membership_payment,
        )

