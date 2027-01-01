"""Regression tests for the open issues fixed in 4.5.1.

Each test fails on 4.5.0 and passes after the fix.
"""

from __future__ import annotations

import asyncio
import time

import pytest

import backon
from backon._common import _config_handlers
from backon._conditions import retry_all, retry_if_exception
from backon._retry._fast import _FastState
from backon._state import Attempt, RetryState

# ---------------------------------------------------------------- #80 max_hedge


class TestMaxHedgeValidation:
    def test_sync_hedge_rejects_zero(self):
        with pytest.raises(ValueError, match="max_hedge"):
            backon.hedge(lambda: "ok", backon.constant, max_hedge=0, jitter=None)

    def test_sync_hedge_rejects_negative(self):
        with pytest.raises(ValueError, match="max_hedge"):
            backon.hedge(lambda: "ok", backon.constant, max_hedge=-1, jitter=None)

    def test_async_hedge_rejects_zero(self):
        async def target():
            return "ok"

        with pytest.raises(ValueError, match="max_hedge"):
            asyncio.run(backon.hedge(target, backon.constant, max_hedge=0, jitter=None))

    def test_non_int_is_a_type_error(self):
        with pytest.raises(TypeError, match="max_hedge"):
            backon.hedge(lambda: "ok", backon.constant, max_hedge="3", jitter=None)

    def test_hedging_retrying_rejects_zero_at_construction(self):
        with pytest.raises(ValueError, match="max_hedge"):
            backon.HedgingRetrying(backon.constant, max_hedge=0)


# ------------------------------------------------------- #51 on_hedge per request


class TestOnHedgeFiresPerHedge:
    def test_sync_handler_runs_once_per_hedge_with_running_count(self):
        seen = []

        result = backon.hedge(
            lambda: "ok",
            backon.constant,
            max_hedge=3,
            max_tries=1,
            jitter=None,
            on_hedge=lambda details: seen.append(details["hedge_count"]),
        )

        assert result == "ok"
        assert seen == [1, 2, 3]

    def test_async_handler_runs_once_per_hedge_with_running_count(self):
        seen = []

        async def target():
            return "ok"

        result = asyncio.run(
            backon.hedge(
                target,
                backon.constant,
                max_hedge=4,
                max_tries=1,
                jitter=None,
                on_hedge=lambda details: seen.append(details["hedge_count"]),
            )
        )

        assert result == "ok"
        assert seen == [1, 2, 3, 4]

    def test_hedging_retrying_call_reports_each_hedge(self):
        seen = []
        with backon.HedgingRetrying(
            backon.constant,
            max_hedge=2,
            max_tries=1,
            jitter=None,
            on_hedge=lambda details: seen.append(details["hedge_count"]),
        ) as h:
            assert h.call(lambda: "ok") == "ok"

        assert seen == [1, 2]


# ------------------------------------------------- #41 retry_all keeps custom wait


class TestRetryAllKeepsCustomWait:
    def _state(self):
        state = RetryState()
        state.outcome = Attempt(tries=1, exception=ValueError("boom"))
        return state

    def test_float_from_sub_condition_is_propagated(self):
        combined = retry_all(
            retry_if_exception(lambda exc: 3.5),
            retry_if_exception(lambda exc: True),
        )
        assert combined(self._state()) == 3.5

    def test_false_still_wins_over_a_custom_wait(self):
        combined = retry_all(
            retry_if_exception(lambda exc: 3.5),
            retry_if_exception(lambda exc: False),
        )
        assert combined(self._state()) is False

    def test_custom_wait_reaches_the_retry_loop(self):
        sleeps = []

        def target():
            raise ValueError("boom")

        with pytest.raises(ValueError):
            backon.retry(
                target,
                backon.constant,
                exception=ValueError,
                max_tries=2,
                jitter=None,
                sleep=sleeps.append,
                condition=retry_all(
                    retry_if_exception(lambda exc: 0.25),
                    retry_if_exception(lambda exc: True),
                ),
            )

        assert sleeps == [0.25]


# ----------------------------------------------------- #34 strings are not handlers


class TestStringHandlers:
    def test_a_string_handler_is_rejected(self):
        with pytest.raises(TypeError, match="callable"):
            _config_handlers("my_callback")

    def test_a_string_inside_a_handler_list_is_rejected(self):
        with pytest.raises(TypeError, match="callable"):
            _config_handlers(["my_callback"])

    def test_a_callable_handler_still_works(self):
        handler = lambda details: None  # noqa: E731
        assert _config_handlers(handler) == [handler]

    def test_a_handler_iterable_still_works(self):
        one = lambda details: None  # noqa: E731
        two = lambda details: None  # noqa: E731
        assert _config_handlers([one, two]) == [one, two]

    def test_decorator_surfaces_the_type_error(self):
        with pytest.raises(TypeError, match="callable"):

            @backon.on_exception(
                backon.constant, ValueError, max_tries=1, jitter=None, on_backoff="x"
            )
            def fail():
                raise ValueError("boom")

            fail()


# ------------------------------------------- #29 empty wait_gen_kwargs stays a dict


class TestEmptyWaitGenKwargs:
    def test_caller_passes_an_empty_dict_not_none(self, monkeypatch):
        captured = {}
        real = backon._retry._classes._retry_sync

        def spy(*args, **kwargs):
            captured.update(kwargs)
            return real(*args, **kwargs)

        monkeypatch.setattr(backon._retry._classes, "_retry_sync", spy)
        caller = backon.RetryingCaller(backon.constant, max_tries=1, jitter=None)
        assert caller(lambda: 42) == 42
        assert captured["wait_gen_kwargs"] == {}
        assert captured["wait_gen_kwargs"] is not None


# --------------------------------------------------- #33 idle_for is idle, not elapsed


class TestIdleForIsIdleTime:
    def test_idle_for_grows_linearly_with_the_waits(self):
        seen = []

        def target():
            raise ValueError("boom")

        def stop(state):
            seen.append(state.idle_for)
            return state.tries >= 5

        with pytest.raises(ValueError):
            backon.retry(
                target,
                backon.constant,
                exception=ValueError,
                interval=0.02,
                jitter=None,
                stop=stop,
            )

        # idle_for is the sum of the waits already slept, so it grows by 0.02 each
        # attempt; the old code added the total elapsed time (0.02, 0.06, 0.12, ...)
        assert seen == pytest.approx([0.0, 0.02, 0.04, 0.06, 0.08])


# ------------------------------------------- #52 wait_combine shares matching kwargs


class TestCombinedWaitKwargs:
    def test_shared_kwargs_reach_the_generator_that_accepts_them(self):
        sleeps = []

        def target():
            raise ValueError("boom")

        with pytest.raises(ValueError):
            backon.retry(
                target,
                backon.wait_combine(backon.expo, backon.constant),
                exception=ValueError,
                max_tries=2,
                jitter=None,
                sleep=sleeps.append,
                base=3,
                interval=0.5,
            )

        # expo(base=3) starts at 1, constant(interval=0.5) adds 0.5
        assert sleeps == [1.5]

    def test_a_kwarg_no_generator_accepts_is_reported(self):
        def target():
            raise ValueError("boom")

        with pytest.raises(TypeError, match="intervl"):
            backon.retry(
                target,
                backon.wait_combine(backon.expo, backon.constant),
                exception=ValueError,
                max_tries=2,
                jitter=None,
                sleep=lambda s: None,
                intervl=0.5,
            )

    def test_chained_generators_filter_too(self):
        chain = backon.wait_chain(backon.expo, backon.constant)(base=2, interval=7)
        assert chain.next() == 1
        assert chain.next() == 7


# --------------------------------------- #35/#45 the fast path exposes the same state


class TestFastPathStateFields:
    def test_fast_state_has_the_documented_fields(self):
        state = _FastState()
        assert hasattr(state, "start_time")
        assert hasattr(state, "idle_for")
        assert hasattr(state, "target")
        assert hasattr(state.outcome, "wait")
        assert hasattr(state.outcome, "tries")

    def test_stop_before_delay_sees_the_upcoming_wait(self):
        attempts = []

        def target():
            attempts.append(time.monotonic())
            raise ValueError("boom")

        started = time.monotonic()
        with pytest.raises(ValueError):
            backon.retry(
                target,
                backon.constant,
                exception=ValueError,
                interval=0.1,
                jitter=None,
                stop=backon.stop_before_delay(0.25),
                max_tries=50,
            )

        # 0.1 + 0.1 + 0.1 >= 0.25 stops on the third attempt instead of running 50
        assert len(attempts) == 3
        assert time.monotonic() - started < 1.0

    def test_custom_condition_can_read_idle_for_in_the_fast_path(self):
        seen = []

        def target():
            raise ValueError("boom")

        def condition(state):
            seen.append(state.idle_for)
            return True

        with pytest.raises(ValueError):
            backon.retry(
                target,
                backon.constant,
                exception=ValueError,
                max_tries=3,
                interval=0.01,
                jitter=None,
                condition=condition,
            )

        assert seen[0] == 0.0
        assert seen[-1] >= 0.01


# ------------------------------------------ #53 a rejected wait-gen kwarg is explained


class TestWaitGenKwargError:
    def test_decorator_names_the_offending_parameter(self):
        condition = retry_if_exception(lambda exc: True)

        with pytest.raises(TypeError) as info:

            @backon.on_exception(
                backon.expo, ValueError, max_tries=3, jitter=None, condition=condition
            )
            def fail():
                raise ValueError("boom")

            fail()

        message = str(info.value)
        assert "condition" in message
        assert "retry call" in message
        assert "Accepted wait generator parameters" in message

    def test_a_typo_is_named_too(self):
        with pytest.raises(TypeError, match="basee"):

            @backon.on_exception(backon.expo, ValueError, max_tries=1, basee=2)
            def fail():
                raise ValueError("boom")

            fail()


# ------------------------------- #33 (review) call statistics count each wait once


class TestIdleForIsNotDoubleCounted:
    def test_call_statistics_report_each_wait_once(self):
        retrying = backon.Retrying(
            backon.constant,
            exception=ValueError,
            max_tries=2,
            interval=0.01,
            jitter=None,
        )

        def target():
            raise ValueError("boom")

        with pytest.raises(ValueError):
            retrying.call(target)

        assert retrying.statistics["idle_for"] == pytest.approx(0.01)


# ------------------------------ #52 (review) nested compositions route kwargs too


class TestNestedComposedWaitKwargs:
    def test_kwargs_reach_the_leaf_generators(self):
        sleeps = []

        def target():
            raise ValueError("boom")

        nested = backon.wait_combine(
            backon.wait_combine(backon.expo, backon.constant), backon.wait_random
        )

        with pytest.raises(ValueError):
            backon.retry(
                target,
                nested,
                exception=ValueError,
                max_tries=2,
                jitter=None,
                sleep=sleeps.append,
                base=2,
                interval=0.5,
                min=0.0,
                max=0.0,
            )

        assert sleeps == [1.5]
