from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0010_alter_order_idempotency_key_and_more"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="order",
            constraint=models.CheckConstraint(
                condition=~models.Q(
                    purpose="MEMBERSHIP",
                    user__isnull=True,
                ),
                name="membership_order_requires_user",
            ),
        ),
    ]