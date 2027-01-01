"""Regression tests for the three bugs found on 4.5.2.

Each one fails (or hangs) on 4.5.2 and passes after the fix.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time

import pytest

import backon
from backon import CircuitBreaker, RetryError, TryAgain


class TestLosingHedgeStops:
    def test_the_process_exits_after_a_hedge_wins(self):
        """hedge() without max_tries: the losers must stop, not retry forever."""
        script = """
import threading
import time

import backon

lock = threading.Lock()
calls = 0


def target():
    global calls
    with lock:
        calls += 1
        me = calls
    if me == 1:
        time.sleep(0.05)
        return "ok"
    # a falsy result is what hedge() retries by default
    return None


result = backon.hedge(target, backon.constant, max_hedge=2, jitter=None, interval=0.01)
print("result", result)
after_return = calls
import time
time.sleep(0.3)
print("calls", after_return, calls)
# one call may already be in flight when the winner returns
assert calls - after_return <= 2, (
    f"losing hedge kept retrying: {after_return} -> {calls}"
)
"""
        completed = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert completed.returncode == 0, completed.stderr
        assert "result ok" in completed.stdout


class TestHalfOpenSurvivesBaseException:
    def _open(self):
        breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=0.01)
        with pytest.raises(ValueError):
            breaker.call(lambda: (_ for _ in ()).throw(ValueError("boom")))
        time.sleep(0.02)
        assert breaker.state.name == "HALF_OPEN"
        return breaker

    def test_keyboard_interrupt_frees_the_trial_slot(self):
        breaker = self._open()

        def interrupt():
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            breaker.call(interrupt)

        # the slot has to be free again, or every later call is refused
        assert breaker.call(lambda: "ok") == "ok"

    def test_system_exit_frees_the_trial_slot(self):
        breaker = self._open()

        def bail():
            raise SystemExit(1)

        with pytest.raises(SystemExit):
            breaker.call(bail)

        assert breaker.call(lambda: "ok") == "ok"

    def test_async_base_exception_frees_the_trial_slot(self):
        breaker = self._open()

        async def interrupt():
            raise KeyboardInterrupt

        async def ok():
            return "ok"

        async def main():
            with pytest.raises(KeyboardInterrupt):
                await breaker.async_call(interrupt)
            return await breaker.async_call(ok)

        assert asyncio.run(main()) == "ok"

    def test_breaker_retrying_frees_the_trial_slot(self):
        breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=0.01)
        retrying = backon.BreakerRetrying(
            backon.constant, breaker=breaker, max_tries=1, jitter=None
        )

        with pytest.raises(ValueError):
            retrying.call(lambda: (_ for _ in ()).throw(ValueError("boom")))
        time.sleep(0.02)

        def interrupt():
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            retrying.call(interrupt)

        assert retrying.call(lambda: "ok") == "ok"

    def test_a_quiet_refusal_still_raises_when_the_slot_is_taken(self):
        breaker = CircuitBreaker(
            failure_threshold=1, recovery_timeout=0.01, half_open_max_calls=1
        )
        with pytest.raises(ValueError):
            breaker.call(lambda: (_ for _ in ()).throw(ValueError("boom")))
        time.sleep(0.02)

        with pytest.raises(KeyboardInterrupt):
            breaker.call(lambda: (_ for _ in ()).throw(KeyboardInterrupt))

        assert breaker.state.name == "HALF_OPEN"
        assert breaker.call(lambda: "ok") == "ok"


class TestTryAgainExhaustionReportsGiveup:
    def test_on_giveup_is_called(self):
        giveups = []

        def target():
            raise TryAgain()

        with pytest.raises(RetryError):
            backon.retry(
                target,
                backon.constant,
                max_tries=2,
                jitter=None,
                on_giveup=giveups.append,
            )

        assert len(giveups) == 1
        assert giveups[0]["tries"] == 2

    def test_retry_error_callback_is_used(self):
        def target():
            raise TryAgain()

        result = backon.retry(
            target,
            backon.constant,
            max_tries=2,
            jitter=None,
            retry_error_callback=lambda details: "fallback",
        )

        assert result == "fallback"

    def test_async_on_giveup_is_called(self):
        giveups = []

        async def target():
            raise TryAgain()

        async def main():
            with pytest.raises(RetryError):
                await backon.retry(
                    target,
                    backon.constant,
                    max_tries=2,
                    jitter=None,
                    on_giveup=giveups.append,
                )

        asyncio.run(main())
        assert len(giveups) == 1

    def test_the_stop_limit_also_reports_a_giveup(self):
        giveups = []

        def target():
            raise TryAgain()

        with pytest.raises(RetryError):
            backon.retry(
                target,
                backon.constant,
                max_tries=10,
                jitter=None,
                stop=backon.stop_after_attempt(2),
                on_giveup=giveups.append,
            )

        assert len(giveups) == 1


class TestExponentialWaitsSaturate:
    def test_wait_random_exponential_without_a_cap(self):
        wait = backon.wait_random_exponential()()
        wait._n = 2000
        # saturates at the largest wait instead of raising OverflowError
        assert wait.next() > 1e300

    def test_fibonacci_without_a_cap(self):
        wait = backon.fibo()
        wait._a = 2**2000
        assert wait.next() == sys.float_info.max

    def test_expo_with_a_float_base(self):
        wait = backon.expo(base=1.5)()
        wait._n = 5000
        assert wait.next() == sys.float_info.max

    def test_a_capped_generator_still_stops_at_the_cap(self):
        wait = backon.wait_random_exponential(multiplier=0.5, max_value=5)()
        wait._n = 2000
        assert 0 <= wait.next() <= 5


class TestAsyncHandlerInSyncLoop:
    def test_an_async_before_handler_raises_a_clear_error(self):
        async def before(details):
            return None

        @backon.on_exception(
            backon.constant, ValueError, max_tries=2, jitter=None, before=before
        )
        def target():
            raise ValueError("boom")

        with pytest.raises(TypeError, match="asynchronous"):
            target()

    def test_an_async_on_backoff_handler_raises_a_clear_error(self):
        async def backoff(details):
            return None

        @backon.on_exception(
            backon.constant, ValueError, max_tries=2, jitter=None, on_backoff=backoff
        )
        def target():
            raise ValueError("boom")

        with pytest.raises(TypeError, match="asynchronous"):
            target()

    def test_an_async_handler_on_an_async_target_still_works(self):
        seen = []

        async def before(details):
            seen.append(details["tries"])

        @backon.on_exception(
            backon.constant, ValueError, max_tries=2, jitter=None, before=before
        )
        async def target():
            raise ValueError("boom")

        async def main():
            with pytest.raises(ValueError):
                await target()

        asyncio.run(main())
        assert seen == [1, 2]


class TestAsyncHedgingUnderTrio:
    def test_the_decorator_returns_under_trio(self):
        trio = pytest.importorskip("trio")
        seen = []

        @backon.on_hedge(
            backon.constant,
            max_hedge=2,
            max_tries=1,
            jitter=None,
            on_hedge=lambda details: seen.append(details["hedge_count"]),
        )
        async def target():
            return "ok"

        async def main():
            return await target()

        assert trio.run(main) == "ok"
        assert sorted(seen) == [1, 2]

    def test_the_functional_api_reports_the_first_error(self):
        trio = pytest.importorskip("trio")

        async def target():
            raise ValueError("boom")

        async def main():
            await backon.hedge(
                target, backon.constant, max_hedge=2, max_tries=1, jitter=None
            )

        with pytest.raises(ValueError, match="boom"):
            trio.run(main)

    def test_a_timeout_without_a_finisher_raises_hedge_error(self):
        trio = pytest.importorskip("trio")

        async def slow():
            await trio.sleep(0.2)
            return "late"

        async def main():
            await backon.hedge(
                slow,
                backon.constant,
                max_hedge=2,
                max_tries=1,
                jitter=None,
                timeout=0.01,
            )

        with pytest.raises(backon.HedgeError):
            trio.run(main)


class TestAsyncGiveupOnTryAgainExhaustion:
    def test_an_async_on_giveup_is_awaited(self):
        seen = []

        async def on_giveup(details):
            seen.append(details["tries"])

        async def target():
            raise TryAgain()

        async def main():
            with pytest.raises(RetryError):
                await backon.retry(
                    target,
                    backon.constant,
                    max_tries=2,
                    jitter=None,
                    on_giveup=on_giveup,
                )

        asyncio.run(main())
        assert seen == [2]

    def test_an_async_retry_error_callback_is_awaited(self):
        async def target():
            raise TryAgain()

        async def callback(details):
            return "fallback"

        async def main():
            return await backon.retry(
                target,
                backon.constant,
                max_tries=2,
                jitter=None,
                retry_error_callback=callback,
            )

        assert asyncio.run(main()) == "fallback"


class TestLosingHedgeStartsNoNewCall:
    def test_the_loser_does_not_call_the_target_again(self):
        import threading

        lock = threading.Lock()
        calls = []

        def target():
            with lock:
                calls.append(threading.current_thread().name)
                me = len(calls)
            if me == 1:
                time.sleep(0.05)
                return "ok"
            return None

        assert (
            backon.hedge(
                target, backon.constant, max_hedge=2, jitter=None, interval=0.2
            )
            == "ok"
        )
        settled = len(calls)
        time.sleep(0.5)
        assert len(calls) == settled


class TestHalfOpenSlotIsOnlyReleasedByItsOwner:
    def test_a_call_that_reserved_nothing_does_not_free_the_probe_slot(self):
        import threading

        breaker = CircuitBreaker(
            failure_threshold=1, recovery_timeout=0.05, half_open_max_calls=1
        )
        entered = threading.Event()
        release = threading.Event()
        outcome = {}

        def slow_from_closed():
            entered.set()
            release.wait(2)
            raise KeyboardInterrupt

        def run():
            try:
                breaker.call(slow_from_closed)
            except BaseException as exc:  # noqa: BLE001 - recorded for the assertion
                outcome["exc"] = exc

        worker = threading.Thread(target=run)
        worker.start()
        entered.wait(2)

        # the breaker opens and the recovery window passes while that call runs
        with pytest.raises(ValueError):
            breaker.call(lambda: (_ for _ in ()).throw(ValueError("boom")))
        time.sleep(0.08)
        assert breaker.state.name == "HALF_OPEN"

        # a probe holds the only slot
        breaker._half_open_calls = 1

        release.set()
        worker.join(2)
        assert isinstance(outcome.get("exc"), KeyboardInterrupt)

        # the interrupted call reserved nothing, so it must not free the probe's slot
        assert breaker._half_open_calls == 1
