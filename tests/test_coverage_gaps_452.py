"""Cover the remaining uncovered branches, with real calls instead of stubs."""

from __future__ import annotations

import asyncio
import inspect
import sys

import pytest

import backon
from backon._common import (
    _config_handlers,
    _default_async_sleep,
    _wait_gen_kwargs_error,
)
from backon._conditions import retry_all, retry_if_exception
from backon._retry._api import _retry_sync
from backon._retry._classes import Retrying
from backon._state import Attempt, RetryState
from backon._wait_gen import _accepted_kwargs, _CombinedWait, _Wait


class TestDefaultAsyncSleep:
    def test_falls_back_to_asyncio_when_trio_is_missing(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "trio", None)
        coro = _default_async_sleep(0)
        try:
            assert inspect.iscoroutine(coro)
        finally:
            coro.close()

    def test_uses_trio_when_no_loop_is_running(self):
        import trio

        async def main():
            await _default_async_sleep(0)

        # a trio.sleep coroutine can only be awaited inside trio.run
        trio.run(main)

    def test_uses_asyncio_inside_a_running_loop(self):
        async def main():
            await _default_async_sleep(0)
            return True

        assert asyncio.run(main()) is True


class TestWaitGenKwargError:
    def test_a_generator_without_an_inspectable_signature(self):
        class Opaque:
            __init__ = object.__init__

        message = _wait_gen_kwargs_error(
            Opaque, {"condition": None}, TypeError("unexpected keyword argument")
        )
        assert "Opaque" in message
        assert "retry call" in message
        assert "Accepted wait generator parameters: none" in message


class TestConfigHandlersRejectsNonCallables:
    def test_a_plain_value_is_rejected(self):
        with pytest.raises(TypeError, match="callable"):
            _config_handlers(42)


class TestRetryAllIgnoresFalsyNonNumbers:
    def _state(self):
        state = RetryState()
        state.outcome = Attempt(tries=1, exception=ValueError("boom"))
        return state

    def test_a_falsy_non_bool_result_stops_the_retries(self):
        combined = retry_all(
            retry_if_exception(lambda exc: True),
            lambda state: None,
        )
        assert combined(self._state()) is False


class TestRetrySyncInnerDefaults:
    def test_wait_gen_kwargs_none_becomes_a_dict(self):
        result = _retry_sync(
            lambda: "ok",
            backon.constant,
            wait_gen_kwargs=None,
            max_tries=1,
            jitter=None,
        )
        assert result == "ok"


class TestDisabledAsyncRetrying:
    def test_async_call_clears_state_when_disabled(self):
        retrying = Retrying(backon.constant, exception=ValueError, max_tries=2)
        retrying._enabled = False

        async def target():
            return "ok"

        assert asyncio.run(retrying.async_call(target)) == "ok"
        assert retrying.statistics == {}


class TestAsyncGiveupMustBeSync:
    def test_an_async_giveup_raises_a_type_error(self):
        async def giveup(exc):
            return False

        @backon.on_exception(
            backon.constant, ValueError, max_tries=2, jitter=None, giveup=giveup
        )
        def fail():
            raise ValueError("boom")

        with pytest.raises(TypeError, match="synchronous predicate"):
            fail()


class TestAsyncNotRetryableRaises:
    def test_an_unlisted_exception_propagates_in_the_async_loop(self):
        async def target():
            raise TypeError("nope")

        with pytest.raises(TypeError, match="nope"):
            asyncio.run(
                backon.retry(
                    target,
                    backon.constant,
                    exception=ValueError,
                    max_tries=3,
                    jitter=None,
                )
            )


class TestWaitGenSignatureFallbacks:
    def test_an_uninspectable_wait_keeps_every_kwarg(self):
        class Opaque(_Wait):
            __init__ = object.__init__

            def next(self, send_value=None):
                return 0.0

        assert _accepted_kwargs(Opaque(), {"anything": 1}) == {"anything": 1}

    def test_a_wait_accepting_arbitrary_kwargs_keeps_every_kwarg(self):
        class Anything(_Wait):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)

            def next(self, send_value=None):
                return 0.0

        assert _accepted_kwargs(Anything(), {"anything": 1}) == {"anything": 1}

    def test_a_chain_reports_a_kwarg_nobody_accepts(self):
        chain = backon.wait_chain(backon.expo, backon.constant)
        with pytest.raises(TypeError, match="intervl"):
            chain(intervl=1)

    def test_a_combination_reports_a_kwarg_nobody_accepts(self):
        combined = _CombinedWait(backon.expo(), backon.constant())
        with pytest.raises(TypeError, match="intervl"):
            combined(intervl=1)


class TestSignatureFallbacks:
    def test_an_uninspectable_generator_is_reported_without_a_parameter_list(self):
        message = _wait_gen_kwargs_error(
            int, {"condition": None}, TypeError("unexpected keyword argument")
        )
        assert "int()" in message

    def test_a_wait_without_a_usable_init_keeps_every_kwarg(self):
        from types import SimpleNamespace

        # a builtin type whose __init__ has no inspectable signature
        assert _accepted_kwargs(SimpleNamespace(), {"anything": 1}) == {"anything": 1}


class TestRetryAllWithNoConditions:
    def test_an_empty_combination_retries(self):
        state = RetryState()
        state.outcome = Attempt(tries=1, exception=ValueError("boom"))
        assert retry_all()(state) is True


class TestGiveupEdgeBranches:
    def test_a_state_without_an_outcome_is_not_retryable(self):
        from backon._retry._helpers import _make_default_condition

        condition = _make_default_condition(ValueError, None, None)
        assert condition(RetryState()) is False

    def test_a_non_coroutine_awaitable_giveup_raises(self):
        class FakeAwaitable:
            def __await__(self):
                yield from ()

        @backon.on_exception(
            backon.constant,
            ValueError,
            max_tries=2,
            jitter=None,
            giveup=lambda exc: FakeAwaitable(),
        )
        def fail():
            raise ValueError("boom")

        with pytest.raises(TypeError, match="synchronous predicate"):
            fail()
