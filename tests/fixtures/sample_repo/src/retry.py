import time


def retry_with_backoff(fn, attempts=5, base_delay=0.5):
    """Call fn until it succeeds, doubling the delay after each failure."""
    delay = base_delay
    for attempt in range(attempts):
        try:
            return fn()
        except Exception:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)
            delay *= 2
