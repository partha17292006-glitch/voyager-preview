"""One deadline and provider cooldown shared by all branches of a specialist turn."""
from contextvars import ContextVar, copy_context
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from time import monotonic, sleep

from core import tracing

current = ContextVar("turn_limits", default=None)


class TurnLimits:
    def __init__(self, started, *, retry_empty=False):
        self.retry_empty = retry_empty
        self.deadline = started + 65
        self.lock = Lock()
        self.retry_at = 0
        self.retry_lock = Lock()

    def remaining(self):
        seconds = self.deadline - monotonic()
        if seconds <= 0:
            raise TimeoutError("Turn deadline reached")
        return seconds

    def before_call(self):
        while True:
            with self.lock:
                delay = self.retry_at - monotonic()
            if delay <= 0:
                return
            if delay >= self.remaining():
                raise TimeoutError("No time for provider cooldown")
            sleep(delay)

    def cooldown(self, wait):
        with self.lock:
            self.retry_at = max(self.retry_at, monotonic() + wait)


def request(model, messages):
    limits = current.get()
    if not limits:
        return model.invoke(messages)
    limits.before_call()
    with tracing.step(None, "Model request", kind="model_attempt"):
        # Enforce a wall-clock bound even for a transport with its own socket retries.
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            timeout = limits.remaining()
            future = pool.submit(copy_context().run, model.invoke, messages)
            return future.result(timeout=timeout)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
