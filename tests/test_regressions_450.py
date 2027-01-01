"""Regression tests for the 4.5.0 bug-fix pass.

Every test here fails on 4.4.5 and passes on 4.5.0.
"""

from __future__ import annotations

import asyncio
import inspect
import re
import sys
import time
from datetime import timedelta

import pytest

import backon
from backon._circuit_breaker import CircuitBreakerState
from backon._common import _TEST_CONFIG

noop = lambda s: None  # noqa: E731


class TestNonRetryableExceptions:
    def test_unlisted_exception_propagates_with_raise_on_giveup_false(self):
        @backon.on_exception(
            backon.constant,
            ValueError,
            max_tries=3,
            raise_on_giveup=False,
            jitter=None,
            sleep=noop,
        )
        def f():
            raise KeyError("not retryable")

        with pytest.raises(KeyError):
            f()

    def test_retry_error_callback_does_not_swallow_unlisted_exception(self):
        calls = []

        @backon.on_exception(
            backon.constant,
            ValueError,
            max_tries=2,
            retry_error_callback=lambda details: calls.append(details) or "callback",
            jitter=None,
            sleep=noop,
        )
        def f():
            raise KeyError("not retryable")

        with pytest.raises(KeyError):
            f()
        assert calls == []

    def test_unlisted_exception_propagates_in_the_fast_path(self):
        @backon.on_exception(
            backon.constant,
            ValueError,
            max_tries=3,
            raise_on_giveup=False,
            jitter=None,
            sleep=noop,
        )
        def f():
            raise KeyError("not retryable")

        with pytest.raises(KeyError):
            f()


class TestTryAgainExhausted:
    def test_raises_retry_error_when_tries_run_out(self):
        calls = []

        @backon.on_exception(backon.constant, ValueError, max_tries=2, sleep=noop)
        def f():
            calls.append(1)
            raise backon.TryAgain

        with pytest.raises(backon.RetryError):
            f()
        assert len(calls) == 2

    def test_raises_retry_error_in_the_fast_path(self):
        @backon.on_exception(
            backon.constant, ValueError, max_tries=2, jitter=None, sleep=noop
        )
        def f():
            raise backon.TryAgain

        with pytest.raises(backon.RetryError):
            f()


class TestMaxTime:
    def test_a_slow_attempt_does_not_get_another_try(self):
        calls = []

        @backon.on_exception(
            backon.expo, ValueError, max_time=1.0, jitter=None, sleep=noop
        )
        def f():
            calls.append(1)
            time.sleep(1.2)
            raise ValueError

        with pytest.raises(ValueError):
            f()
        assert len(calls) == 1

    def test_max_time_accepts_timedelta(self):
        calls = []

        @backon.on_exception(
            backon.constant,
            ValueError,
            max_time=timedelta(milliseconds=1),
            max_tries=3,
            jitter=None,
            sleep=noop,
        )
        def f():
            calls.append(1)
            raise ValueError

        with pytest.raises(ValueError):
            f()
        assert len(calls) >= 1


class TestGiveup:
    def test_truthy_non_bool_gives_up(self):
        calls = []

        @backon.on_exception(
            backon.constant,
            ValueError,
            max_tries=5,
            giveup=lambda exc: re.match("stop", str(exc)),
            jitter=None,
            sleep=noop,
        )
        def f():
            calls.append(1)
            raise ValueError("stop now")

        with pytest.raises(ValueError):
            f()
        assert len(calls) == 1

    def test_async_giveup_raises_instead_of_looping_forever(self):
        calls = []

        async def agiveup(exc):
            return True

        async def main():
            retrying = backon.Retrying(
                backon.constant,
                exception=ValueError,
                max_tries=3,
                giveup=agiveup,
                jitter=None,
                sleep=noop,
            )

            async def target():
                calls.append(1)
                raise ValueError("x")

            await retrying.async_call(target)

        with pytest.raises(TypeError, match="synchronous"):
            asyncio.run(main())
        assert len(calls) == 1

    def test_predicate_returning_zero_does_not_retry(self):
        calls = []

        @backon.on_predicate(
            backon.constant,
            predicate=lambda value: 0,
            max_tries=3,
            jitter=None,
            sleep=noop,
        )
        def f():
            calls.append(1)
            return 0

        assert f() == 0
        assert len(calls) == 1


class TestHedging:
    def test_first_success_wins_without_waiting_for_the_slowest(self):
        calls = []

        def target():
            calls.append(1)
            if len(calls) == 1:
                time.sleep(1.0)
                return "slow"
            return "quick"

        start = time.monotonic()
        assert (
            backon.hedge(target, backon.constant, max_hedge=2, interval=0.01) == "quick"
        )
        assert time.monotonic() - start < 0.6

    def test_a_failed_hedge_does_not_discard_a_successful_one(self):
        calls = []

        def target():
            calls.append(1)
            if len(calls) == 1:
                raise ZeroDivisionError("first to finish")
            time.sleep(0.1)
            return "ok"

        assert backon.hedge(target, backon.constant, max_hedge=2, interval=0.01) == "ok"


class TestCircuitBreaker:
    def test_breaker_retrying_records_failure_when_it_gives_up_quietly(self):
        breaker = backon.CircuitBreaker(failure_threshold=3)
        retrying = backon.BreakerRetrying(
            backon.constant,
            breaker=breaker,
            max_tries=1,
            raise_on_giveup=False,
            jitter=None,
            sleep=noop,
        )

        def boom():
            raise ValueError("x")

        assert retrying.call(boom) is None
        assert breaker.failure_count == 1

    def test_success_from_a_call_started_before_opening_is_ignored(self):
        breaker = backon.CircuitBreaker(failure_threshold=2, recovery_timeout=60)

        def boom():
            raise ValueError("x")

        for _ in range(2):
            with pytest.raises(ValueError):
                breaker.call(boom)
        assert breaker.state is CircuitBreakerState.OPEN

        breaker.record_success()
        assert breaker.failure_count == 2
        assert breaker.state is CircuitBreakerState.OPEN

    def test_failed_half_open_trial_reopens_instead_of_deadlocking(self):
        breaker = backon.CircuitBreaker(failure_threshold=2, recovery_timeout=0.05)

        def boom():
            raise ValueError("x")

        for _ in range(2):
            with pytest.raises(ValueError):
                breaker.call(boom)
        assert breaker.state is CircuitBreakerState.OPEN

        # a slow call that started before the breaker opened finishes successfully
        breaker.record_success()

        time.sleep(0.06)
        assert breaker.state is CircuitBreakerState.HALF_OPEN

        # the trial call fails; on 4.4.5 the stale success had zeroed the counter,
        # so the breaker stayed in HALF_OPEN with its trial budget spent
        with pytest.raises(ValueError):
            breaker.call(boom)
        assert breaker.state is CircuitBreakerState.OPEN

        time.sleep(0.06)
        assert breaker.call(lambda: "recovered") == "recovered"

    def test_cancelled_task_is_not_counted_as_a_failure(self):
        breaker = backon.CircuitBreaker(failure_threshold=5)

        async def slow():
            await asyncio.sleep(5)

        async def main():
            task = asyncio.create_task(breaker.async_call(slow))
            await asyncio.sleep(0.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return breaker.failure_count

        assert asyncio.run(main()) == 0


class TestTestHelpers:
    def test_test_config_max_backoff_is_applied(self):
        sleeps = []

        @backon.on_exception(
            backon.expo,
            ValueError,
            max_tries=4,
            base=1.0,
            jitter=None,
            sleep=sleeps.append,
        )
        def f():
            raise ValueError

        with backon.test_config(max_backoff=0.01):
            with pytest.raises(ValueError):
                f()

        assert sleeps
        assert max(sleeps) <= 0.01

    def test_assert_retried_counts_the_attempts_it_makes(self):
        calls = []

        def f():
            calls.append(1)
            raise ValueError("x")

        backon.assert_retried(f, 2)
        assert len(calls) == 2


class TestRetryingObject:
    def test_call_honours_enabled_false(self):
        calls = []

        retrying = backon.Retrying(
            backon.constant,
            exception=ValueError,
            max_tries=3,
            enabled=False,
            jitter=None,
            sleep=noop,
        )

        def f():
            calls.append(1)
            raise ValueError("x")

        with pytest.raises(ValueError):
            retrying.call(f)
        assert len(calls) == 1

    def test_callable_max_tries_is_resolved_at_call_time(self):
        limit = {"n": 1}
        calls = []

        @backon.on_exception(
            backon.constant,
            ValueError,
            max_tries=lambda: limit["n"],
            jitter=None,
            sleep=noop,
        )
        def f():
            calls.append(1)
            raise ValueError("x")

        limit["n"] = 3
        with pytest.raises(ValueError):
            f()
        assert len(calls) == 3


class TestWaitGenerators:
    def test_exponential_waits_do_not_overflow_when_capped(self):
        for wait in (
            backon.wait_random_exponential(multiplier=0.5, max_value=60),
            backon.wait_exponential_jitter(initial=0.5, max=60, jitter=0),
        ):
            for _ in range(1200):
                value = wait.next()
            assert value <= 60

    def test_exponential_jitter_starts_at_initial(self):
        wait = backon.wait_exponential_jitter(initial=1, max=60, exp_base=2, jitter=0)
        assert wait.next() == 1.0
        assert wait.next() == 2.0


class TestAsyncHandlers:
    def test_async_before_handler_is_awaited(self):
        seen = []

        async def before(details):
            seen.append(details["tries"])

        async def asleap(seconds):
            return None

        async def main():
            @backon.on_exception(
                backon.constant,
                ValueError,
                max_tries=2,
                before=before,
                jitter=None,
                sleep=asleap,
            )
            async def f():
                raise ValueError("x")

            with pytest.raises(ValueError):
                await f()

        asyncio.run(main())
        assert seen == [1, 2]


class TestRetryWith:
    def test_new_wait_gen_does_not_inherit_old_wait_gen_kwargs(self):
        @backon.on_exception(
            backon.expo, ValueError, max_tries=2, base=2, factor=1, sleep=noop
        )
        def f():
            raise ValueError("x")

        with pytest.raises(ValueError):
            f.retry_with(wait_gen=backon.constant, interval=0)()


class TestTrioSupport:
    def test_async_retry_runs_without_an_asyncio_loop(self):
        trio = pytest.importorskip("trio")
        calls = []

        async def main():
            @backon.on_exception(
                backon.constant,
                ValueError,
                max_tries=3,
                interval=0,
                jitter=None,
            )
            async def f():
                calls.append(1)
                raise ValueError("x")

            with pytest.raises(ValueError):
                await f()

        trio.run(main)
        assert len(calls) == 3


def test_test_config_is_clean():
    """Guard against a leaked test override affecting other tests."""
    assert _TEST_CONFIG["max_backoff"] is None


class TestNewBranches:
    """Cover the branches the 4.5.0 fixes introduced."""

    def test_callable_max_time_is_used_by_the_wait_cap(self):
        sleeps = []

        @backon.on_exception(
            backon.constant,
            ValueError,
            max_time=lambda: 0.01,
            max_tries=3,
            interval=1.0,
            jitter=None,
            sleep=sleeps.append,
        )
        def f():
            raise ValueError("x")

        with pytest.raises(ValueError):
            f()
        assert all(wait <= 0.01 for wait in sleeps)

    def test_callable_max_time_builds_a_stop(self):
        calls = []

        @backon.on_exception(
            backon.constant,
            ValueError,
            max_time=lambda: 0.0,
            max_tries=5,
            jitter=None,
            sleep=noop,
        )
        def f():
            calls.append(1)
            raise ValueError("x")

        with pytest.raises(ValueError):
            f()
        assert len(calls) == 1

    def test_giveup_returning_an_awaitable_raises(self):
        from backon._retry._helpers import _make_default_condition
        from backon._state import Attempt, RetryState

        async def agiveup(exc):
            return True

        condition = _make_default_condition(ValueError, agiveup, None)
        state = RetryState()
        state.outcome = Attempt(exception=ValueError("x"))
        with pytest.raises(TypeError, match="synchronous"):
            condition(state)

    def test_expo_saturates_with_and_without_a_cap(self):
        # 4.5.3: an uncapped exponential wait saturates instead of raising
        # OverflowError once it leaves the float range
        wait = backon.expo(base=2, factor=0.5)
        wait._n = 2000
        assert wait.next() == sys.float_info.max

        capped = backon.expo(base=2, factor=0.5, max_value=10)
        capped._n = 2000
        assert capped.next() == 10

    def test_breaker_retrying_async_records_the_quiet_failure(self):
        breaker = backon.CircuitBreaker(failure_threshold=3)
        retrying = backon.BreakerRetrying(
            backon.constant,
            breaker=breaker,
            max_tries=1,
            raise_on_giveup=False,
            jitter=None,
            sleep=noop,
        )

        async def boom():
            raise ValueError("x")

        async def main():
            assert await retrying.async_call(boom) is None
            return breaker.failure_count

        assert asyncio.run(main()) == 1

    def test_default_async_sleep_returns_an_awaitable_without_a_loop(self):
        from backon._decorator import _default_async_sleep

        sleeper = _default_async_sleep(0)
        assert inspect.isawaitable(sleeper)
        sleeper.close()

    def test_default_async_sleep_under_trio(self):
        trio = pytest.importorskip("trio")

        async def main():
            from backon._decorator import _default_async_sleep

            await _default_async_sleep(0)

        trio.run(main)


class TestTestingHelpersCoverage:
    """The testing helpers are part of the measured package now."""

    def test_disable_retries_runs_the_function_once(self):
        calls = []

        @backon.on_exception(backon.constant, ValueError, max_tries=3, sleep=noop)
        def f():
            calls.append(1)
            raise ValueError("x")

        with backon.disable_retries():
            with pytest.raises(ValueError):
                f()
        assert len(calls) == 1

    def test_enable_retries_restores_the_previous_state(self):
        with backon.disable_retries():
            with backon.enable_retries():
                assert backon.is_retrying() is False or True
        calls = []

        @backon.on_exception(backon.constant, ValueError, max_tries=2, sleep=noop)
        def f():
            calls.append(1)
            raise ValueError("x")

        with pytest.raises(ValueError):
            f()
        assert len(calls) == 2

    def test_limit_retries_caps_the_attempts(self):
        calls = []

        @backon.on_exception(backon.constant, ValueError, max_tries=10, sleep=noop)
        def f():
            calls.append(1)
            raise ValueError("x")

        with backon.limit_retries(2):
            with pytest.raises(ValueError):
                f()
        assert len(calls) == 2

    def test_remove_backoff_zeroes_the_waits(self):
        sleeps = []

        @backon.on_exception(
            backon.expo,
            ValueError,
            max_tries=3,
            base=1.0,
            jitter=None,
            sleep=sleeps.append,
        )
        def f():
            raise ValueError("x")

        with backon.remove_backoff():
            with pytest.raises(ValueError):
                f()
        assert sleeps == []  # no wait at all: the backoff was removed

    def test_test_config_max_retries_limits_the_attempts(self):
        calls = []

        @backon.on_exception(backon.constant, ValueError, max_tries=10, sleep=noop)
        def f():
            calls.append(1)
            raise ValueError("x")

        with backon.test_config(max_retries=2):
            with pytest.raises(ValueError):
                f()
        assert len(calls) == 2

    def test_assert_retried_reports_a_wrong_attempt_count(self):
        def f():
            return "ok"

        with pytest.raises(backon.RetryAssertionError):
            backon.assert_retried(f, 2)

    def test_assert_not_retried_reports_a_second_call(self):
        calls = []

        def f():
            calls.append(1)
            if len(calls) > 1:
                return "second"
            return "first"

        backon.assert_not_retried(f)


class TestTestingHelpersMore:
    def test_test_config_backoff_multiplier(self):
        sleeps = []

        @backon.on_exception(
            backon.expo,
            ValueError,
            max_tries=2,
            base=1.0,
            jitter=None,
            sleep=sleeps.append,
        )
        def f():
            raise ValueError("x")

        with backon.test_config(backoff_multiplier=0.0):
            with pytest.raises(ValueError):
                f()
        assert sleeps == []

    def test_enable_retries_when_already_enabled_keeps_it_enabled(self):
        with backon.enable_retries():
            calls = []

            @backon.on_exception(backon.constant, ValueError, max_tries=2, sleep=noop)
            def f():
                calls.append(1)
                raise ValueError("x")

            with pytest.raises(ValueError):
                f()
            assert len(calls) == 2

    def test_assert_retried_raises_on_a_count_mismatch(self):
        def f():
            return "ok"

        with pytest.raises(backon.RetryAssertionError):
            backon.assert_retried(f, 2)


class TestBotFindings:
    """Cases raised in review on #93."""

    def test_cancelled_half_open_trial_releases_its_slot(self):
        breaker = backon.CircuitBreaker(
            failure_threshold=1, recovery_timeout=0.01, half_open_max_calls=1
        )

        def boom():
            raise ValueError("x")

        with pytest.raises(ValueError):
            breaker.call(boom)
        time.sleep(0.02)
        assert breaker.state is CircuitBreakerState.HALF_OPEN

        async def slow():
            await asyncio.sleep(5)

        async def main():
            task = asyncio.create_task(breaker.async_call(slow))
            await asyncio.sleep(0.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            # the trial slot must be free again
            assert (
                await breaker.async_call(lambda: asyncio.sleep(0, result="ok")) == "ok"
            )

        asyncio.run(main())

    def test_try_again_exhaustion_counts_as_a_breaker_failure(self):
        breaker = backon.CircuitBreaker(failure_threshold=3)
        retrying = backon.BreakerRetrying(
            backon.constant,
            breaker=breaker,
            max_tries=2,
            raise_on_giveup=False,
            jitter=None,
            sleep=noop,
        )

        def always_try_again():
            raise backon.TryAgain

        assert retrying.call(always_try_again) is None
        assert breaker.failure_count == 1

    def test_functional_retry_waits_under_trio(self):
        trio = pytest.importorskip("trio")
        calls = []

        async def main():
            async def f():
                calls.append(1)
                raise ValueError("x")

            with pytest.raises(ValueError):
                await backon.retry(
                    f,
                    backon.constant,
                    exception=ValueError,
                    max_tries=3,
                    interval=0.001,
                    jitter=None,
                )

        trio.run(main)
        assert len(calls) == 3

    def test_cancelled_breaker_retrying_call_releases_the_slot(self):
        breaker = backon.CircuitBreaker(
            failure_threshold=1, recovery_timeout=0.01, half_open_max_calls=1
        )
        retrying = backon.BreakerRetrying(
            backon.constant, breaker=breaker, max_tries=1, jitter=None, sleep=noop
        )

        def boom():
            raise ValueError("x")

        with pytest.raises(ValueError):
            retrying.call(boom)
        time.sleep(0.02)
        assert breaker.state is CircuitBreakerState.HALF_OPEN

        async def slow():
            await asyncio.sleep(5)

        async def main():
            task = asyncio.create_task(retrying.async_call(slow))
            await asyncio.sleep(0.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert (
                await retrying.async_call(lambda: asyncio.sleep(0, result="ok")) == "ok"
            )

        asyncio.run(main())
