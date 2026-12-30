import logging
from collections.abc import Callable

from payments.models import Order, Payment
from payments.providers.base import ProviderResult

logger = logging.getLogger(__name__)

Handler = Callable[[Order, Payment, ProviderResult], None]
_handlers: dict[str, list[Handler]] = {}


def register_handler(purpose: str, handler: Handler) -> None:
    _handlers.setdefault(purpose, []).append(handler)


def get_handlers(purpose: str) -> tuple[Handler, ...]:
    handlers = tuple(_handlers.get(purpose, ()))
    if not handlers:
        logger.info("No payment handlers registered for purpose %s", purpose)
    return handlers


def reset_handlers() -> None:
    _handlers.clear()