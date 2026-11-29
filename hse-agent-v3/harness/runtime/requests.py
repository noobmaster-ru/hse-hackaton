import math
import random
import signal
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from .openrouter import ProviderError


@dataclass
class RequestPacing:
    """One monotonic not-before time for sequential calls on a batch's route."""
    earliest: float = 0.0


def retry_delay(header):
    try:
        seconds = float(header)
    except (TypeError, ValueError):
        try:
            date = parsedate_to_datetime(header)
            seconds = (date - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return 0.0
    return max(0.0, seconds) if math.isfinite(seconds) else 0.0


def rate_limit_delay(retries, reset_ms):
    # Equal jitter gives even the first retry a minimum four-second cooldown.
    upper = min(60, 8 * 2 ** min(retries, 3))
    delay = random.uniform(upper / 2, upper)
    if isinstance(reset_ms, str) and reset_ms.isascii() and reset_ms.isdecimal() and len(reset_ms) <= 15:
        delay = max(delay, int(reset_ms) / 1000 - time.time())
    return delay


class RequestTimeout(ProviderError):
    """The local timer interrupted the provider request."""


def timed_request(provider, payload, timeout):
    # Socket read timeouts alone do not bound a trickling HTTP response.
    def expire(*_):
        raise RequestTimeout(f"{provider.name} request timeout")
    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        return provider.complete(payload)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
