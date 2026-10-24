from .models import Payment

def translate_paystack_status(status: str | None) -> Payment.Status | None:
    match status:
        case "pending" | "ongoing" | "processing" | "queued":
            return Payment.Status.PROCESSING
        case "failed" | "abandoned":
            return Payment.Status.FAILED
        case "reversed":
            return Payment.Status.REVERSED
        case "disputed":
            return Payment.Status.DISPUTED
        case "success":
            return Payment.Status.SUCCEEDED
        case _:
            return None