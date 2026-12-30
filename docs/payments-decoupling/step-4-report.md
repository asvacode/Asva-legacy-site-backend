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

No step 4 commit has been made; this checkpoint is awaiting approval. Files changed:

- `payments/views.py` — return 401 for anonymous membership creation and choose the authenticated request user for membership orders.
- `payments/serializers.py` — reject `guest_email`, `user`, and `user_id` on membership orders.
- `payments/tests.py` — change only the guest-checkout test input purpose from `MEMBERSHIP` to `EVENT_TICKET`; no assertions were edited.
- `docs/payments-decoupling/step-4-report.md` — this report.

### API Response

An unauthenticated `POST /api/payments/orders` with `purpose: "MEMBERSHIP"` returns HTTP 401 with this JSON body:

```json
{"detail": "Authentication credentials were not provided."}
```

An authenticated membership request that includes `guest_email` is rejected by serializer validation with HTTP 400 and a `guest_email` error. A membership request that supplies `user` or `user_id` is also rejected; the view associates the order only with `request.user`.

`create_order` and its signature are unchanged. Existing idempotency conflict checks still compare `user` and `guest_email`. `DEV_CENTER_BOOKING` and `EVENT_TICKET` retain the prior user/guest branching in the view and serializer.

### Static Verification

- `venv/bin/python -m py_compile payments/serializers.py payments/views.py payments/tests.py` — passed; no output.
- Grep `from accounts|import accounts` under `payments/` still finds only `payments/serializers.py:69`, in the protected deprecated `PaymentClaimCreateSerializer`; that path was not changed.
- The membership handler still receives `order` and calls `activate_user_profile(order)`; `accounts/services.py` reads `user = order.user`.
- No tests, Django management commands, database commands, migrations, or package installs were run.

### Django and Migration Plan

- `requirements.txt` pins Django `5.2.13`; checkpoint 4b should use `CheckConstraint(condition=...)`.
- Latest existing payments migration: `payments/migrations/0010_alter_order_idempotency_key_and_more.py`.
- Planned new migration dependency: `("payments", "0010_alter_order_idempotency_key_and_more")`.
- The migration has not been written or applied at checkpoint 1.
- Owner pre-check SQL:

```sql
SELECT COUNT(*) FROM payments_order WHERE purpose = 'MEMBERSHIP' AND user_id IS NULL;
```

## Backend Grep Inventory

Command: `rg -n --glob '!frontend/**' --glob '!**/frontend/**' 'guest_email|purpose=' .` Run before this report was created. Line numbers below are from that checkpoint 1 scan.

### Payments

- `payments/lifecycle.py`: 203, 209, 215, 218, 231.
- `payments/migrations/0008_remove_payment_purpose_remove_payment_user_and_more.py`: 49.
- `payments/models.py`: 36.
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
- `payments/tests.py:30-36` has a service-test helper that creates guest `MEMBERSHIP` orders; direct membership fixtures in `payments/tests.py:102-119` also use `user=None`. Those setups will violate the new database constraint in checkpoint 4b unless changed to authenticated-user membership fixtures. Update setup only; do not alter assertions.
- `payments/tests.py:test_guest_order_and_payment_initialization` had an API setup that attempted guest membership. Its purpose input was changed to `EVENT_TICKET`; existing assertions were left untouched. The test suite was not run.
- Existing `accounts/tests.py:172,278` reference `Payment.Purpose.ACCOUNT_CREATION`, although current `Payment` has no `Purpose` enum. This appears to be stale test setup, predates step 4, and was not changed.
- The known stale assertion in `test_guest_order_and_payment_initialization` about the `paystack_initialize` call omitting `purpose` remains untouched.