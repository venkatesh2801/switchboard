"""Stops sending requests to a provider that keeps failing.

Without this, every request to a dead provider first waits for its retries or its timeout.
After a number of failures in a row, the provider is paused and its requests go straight
to the next one in the list. When the pause is over, one request may test the provider: if
it answers, everybody may use it again, and if it fails, the next pause begins.

This is kept in memory. A second gateway process would find out for itself.
"""

import logging
import time

from app.providers.base import ErrorKind, ProviderError

logger = logging.getLogger("switchboard")

# The provider is broken. The other kinds show that it still answers, such as a rate limit.
BROKEN = {ErrorKind.FAILED, ErrorKind.TIMEOUT, ErrorKind.UNREACHABLE}


class Breaker:
    """Nothing here waits, so no other request can come in between a check and a change."""

    def __init__(self, provider: str, max_failures: int, pause_seconds: float) -> None:
        self._provider = provider
        self._max_failures = max_failures  # 0 means never pause
        self._pause = pause_seconds
        self._paused_until: float | None = None
        self.failures = 0  # in a row

    @property
    def status(self) -> str:
        if self._paused_until is None:
            return "ok"
        return "paused" if self.seconds_left else "testing"  # the next request is the test

    @property
    def seconds_left(self) -> float:
        """How long the pause still lasts. 0 means the provider may be asked."""
        if self._paused_until is None:
            return 0
        return max(self._paused_until - time.monotonic(), 0)

    def check(self) -> None:
        if left := self.seconds_left:
            raise ProviderError(
                ErrorKind.PAUSED,
                f"The provider {self._provider!r} keeps failing, so it is paused",
                retry_after=left,
            )

    def start(self) -> None:
        """Call this right before asking the provider."""
        self.check()
        if self._paused_until is not None:
            # This request is the test. The others stay paused until its result is known. If it
            # never reports one, the time limit lets another request try.
            self._paused_until = time.monotonic() + self._pause

    def answers(self) -> None:
        """The provider is there, but the reply is not finished or not a good one."""
        if self._paused_until is not None:
            logger.info("Provider %s answers again", self._provider)
        self._paused_until = None

    def succeeded(self) -> None:
        self.answers()
        self.failures = 0

    def failed(self, kind: ErrorKind) -> None:
        if kind is ErrorKind.OVERLOADED:  # our own fault, so the provider was never tested
            if self._paused_until is not None:
                self._paused_until = time.monotonic()
        elif kind not in BROKEN:
            self.answers()
        else:
            self.failures += 1
            if self._max_failures and self.failures >= self._max_failures:
                if not self.seconds_left:  # many requests can fail together, one line is enough
                    logger.warning(
                        "Provider %s failed %d times in a row (last: %s), paused for %g s",
                        self._provider,
                        self.failures,
                        kind,
                        self._pause,
                    )
                self._paused_until = time.monotonic() + self._pause
