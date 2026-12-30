# Payments Decoupling: Step 4

> **NOT VERIFIED BY TESTS**

## Starting State

- `git status --short`: clean.
- `git diff --stat`: empty.
- Starting HEAD: `7cf8cf7 refactor(accounts): register membership payment handler`.
- Recent history from `git log --oneline -10`:
  - `7cf8cf7` refactor(accounts): register membership payment handler
  - `dc22552` refactor(payments): dispatch lifecycle handlers
  - `6671c38` cleaned up lifecycle and payment handler functions in service.py
  - `6d3e286` refactor(payments): apply normalized provider results
  - `c898b5e` refactor(payments): extract Paystack adapter
  - `db1916e` refactor(payments): add provider boundary types
  - `251cc2a` Merge pull request #24 from asvacode/fix/payment_status
  - `114f7c4` fix: fixed status code message sent
  - `26bd92d` Merge pull request #23 from asvacode/feat/seed-group-numbers
  - `3d38fcb` feat: modified build.sh to download seed data, seed existing members and cleanup

## Checkpoint 1: API

Commit: `7a1d5f8` (`feat(payments): require users for membership orders`). Files changed:

- `payments/views.py` — return 401 for anonymous membership creation and choose the authenticated request user for membership orders.
- `payments/serializers.py` — reject `guest_email`, `user`, and `user_id` on membership orders.
- `payments/tests.py` — change only the guest-checkout test input purpose from `MEMBERSHIP` to `EVENT_TICKET`; no assertions were edited.
- `docs/payments-decoupling/step-4-report.md` — this report.

## Checkpoint 2: Database Constraint

Checkpoint 2 changes are not committed; approval is pending. `Order.Meta.constraints` and `payments/migrations/0011_order_membership_requires_user.py` now enforce that membership orders have a non-null user. The migration depends on `0010_alter_order_idempotency_key_and_more.py`; Django 5.2.13 supports and uses `CheckConstraint(condition=...)`. The migration was hand-written and has not been applied.

Test setup changes made because the constraint invalidates guest membership fixtures; assertions were not changed:

- `OrderCheckoutTests.create_order` now creates membership orders with `self.user` and an empty `guest_email` instead of a guest.
- The duplicate idempotency setup in `test_order_creation_is_idempotent_and_rejects_key_reuse` now uses `self.user` and an empty `guest_email`.
- The key-conflict setup in that same test now uses `self.user` and an empty `guest_email`.

### API Response

An unauthenticated `POST /api/payments/orders` with `purpose: "MEMBERSHIP"` returns HTTP 401 with this JSON body:

```json
{"detail": "Authentication credentials were not provided."}
```

An authenticated membership request that includes `guest_email` is rejected by serializer validation with HTTP 400 and a `guest_email` error. A membership request that supplies `user` or `user_id` is also rejected; the view associates the order only with `request.user`.

`create_order` and its signature are unchanged. Existing idempotency conflict checks still compare `user` and `guest_email`. `DEV_CENTER_BOOKING` and `EVENT_TICKET` retain the prior user/guest branching in the view and serializer.

### Static Verification

- `venv/bin/python -m py_compile payments/serializers.py payments/views.py payments/tests.py` — passed; no output.
- `venv/bin/python -m py_compile payments/models.py payments/tests.py payments/migrations/0011_order_membership_requires_user.py` — passed; no output.
- Grep `from accounts|import accounts` under `payments/` still finds only `payments/serializers.py:69`, in the protected deprecated `PaymentClaimCreateSerializer`; that path was not changed.
- The membership handler still receives `order` and calls `activate_user_profile(order)`; `accounts/services.py` reads `user = order.user`.
- Other-purpose order creation (`DEV_CENTER_BOOKING` and `EVENT_TICKET`) remains unchanged from checkpoint 1.
- No tests, Django management commands, database commands, migrations, or package installs were run.

### Django and Migration Plan

- `requirements.txt` pins Django `5.2.13`; checkpoint 4b should use `CheckConstraint(condition=...)`.
- Latest existing payments migration: `payments/migrations/0010_alter_order_idempotency_key_and_more.py`.
- Planned new migration dependency: `("payments", "0010_alter_order_idempotency_key_and_more")`.
- `payments/migrations/0011_order_membership_requires_user.py` is the hand-written constraint migration; it has not been applied.
- Owner pre-check SQL:

```sql
SELECT COUNT(*) FROM payments_order WHERE purpose = 'MEMBERSHIP' AND user_id IS NULL;
```

## Backend Grep Inventory

Command: `rg -n --glob '!frontend/**' --glob '!**/frontend/**' --glob '!docs/payments-decoupling/step-4-report.md' 'guest_email|purpose=' .` Line numbers below are from the checkpoint 2 scan.

### Payments

- `payments/lifecycle.py`: 203, 209, 215, 218, 231.
- `payments/migrations/0008_remove_payment_purpose_remove_payment_user_and_more.py`: 49.
- `payments/migrations/0011_order_membership_requires_user.py`: 15.
- `payments/models.py`: 36, 65.
- `payments/providers/paystack.py`: 236.
- `payments/README.md`: 15, 19.
- `payments/serializers.py`: 17, 28, 30, 39, 41.
- `payments/services.py`: 39, 84, 90, 99, 126.
- `payments/views.py`: 132, 133, 139.

### Accounts

- `accounts/services.py`: 21, 24.

### Tests

- `payments/tests.py`: 33, 36, 49, 54, 98, 104, 107, 116, 119.
- `accounts/tests.py`: 172, 278.

### Admin

- No matches.

### Other

- `docs/payments-decoupling/step-2-map.md`: 12.
- `docs/payments-decoupling/step-2-report.md`: 64.
- `docs/payments-decoupling/product-rules.md`: 12.

## Readers, Follow-Up, and Suspected Issues

- `payments/services.py:99` chooses the payment email from `order.user.email` or `order.guest_email`; both fields remain supported for guest ticket purchases.
- `payments/views.py` uses `order.user_id` to enforce payment initialization ownership.
- `accounts/handlers.py` passes the membership order to `activate_user_profile`; that service reads `order.user`. Its guest-email fallback is intentionally unchanged in step 4 and is scheduled for step 5.
- The frontend join flow may continue sending guest membership requests and will receive the 401 response until its separate follow-up task ships. No frontend files were read or changed.
- The guest `MEMBERSHIP` test helper and idempotency fixtures were updated in checkpoint 2 as listed above. Remaining guest checkout setup uses `EVENT_TICKET` and stays valid.
- `payments/tests.py:test_guest_order_and_payment_initialization` had an API setup that attempted guest membership. Its purpose input was changed to `EVENT_TICKET`; existing assertions were left untouched. The test suite was not run.
- Existing `accounts/tests.py:172,278` reference `Payment.Purpose.ACCOUNT_CREATION`, although current `Payment` has no `Purpose` enum. This appears to be stale test setup, predates step 4, and was not changed.
- The known stale assertion in `test_guest_order_and_payment_initialization` about the `paystack_initialize` call omitting `purpose` remains untouched.
- The pre-check SQL has not been run, so existing rows that would violate the constraint have not been ruled out. The owner must confirm the count is zero before applying migration 0011.