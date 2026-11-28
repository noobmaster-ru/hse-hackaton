import signal
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from .openrouter import ProviderError


def retry_delay(header):
    try:
        return max(0, float(header))
    except (TypeError, ValueError):
        try:
            return max(0, (parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return 0


def timed_request(provider, payload, timeout):
    # Socket read timeouts alone do not bound a trickling HTTP response.
    def expire(*_):
        raise TimeoutError("request deadline")
    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        return provider.complete(payload)
    except TimeoutError:
        raise ProviderError(f"{provider.name} request timeout") from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
