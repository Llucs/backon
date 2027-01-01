"""Exercise the hedging paths that the behavioural suite does not reach."""

from __future__ import annotations

import asyncio

import pytest

from backon import HedgeError, HedgingRetrying, hedge, on_hedge, wait_none


class TestAllHedgesFail:
    def test_sync_raises_the_first_error(self):
        def target():
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            hedge(target, wait_none, max_hedge=2, max_tries=1, jitter=None)

    def test_async_raises_the_first_error(self):
        async def target():
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            asyncio.run(hedge(target, wait_none, max_hedge=2, max_tries=1, jitter=None))

    def test_sync_timeout_without_a_finisher_raises_hedge_error(self):
        import time

        def slow():
            time.sleep(0.2)
            return "late"

        with pytest.raises(HedgeError, match="all hedged requests failed"):
            hedge(slow, wait_none, max_hedge=2, max_tries=1, jitter=None, timeout=0.01)

    def test_async_timeout_without_a_finisher_raises_hedge_error(self):
        async def slow():
            await asyncio.sleep(0.2)
            return "late"

        with pytest.raises(HedgeError, match="all hedged requests failed"):
            asyncio.run(
                hedge(
                    slow, wait_none, max_hedge=2, max_tries=1, jitter=None, timeout=0.01
                )
            )


class TestOnHedgeDecorator:
    def test_sync_decorator_returns_the_value(self):
        @on_hedge(wait_none, max_hedge=2, max_tries=1, jitter=None)
        def target(value):
            return value * 2

        assert target(21) == 42

    def test_async_decorator_returns_the_value(self):
        @on_hedge(wait_none, max_hedge=2, max_tries=1, jitter=None)
        async def target(value):
            return value * 2

        assert asyncio.run(target(21)) == 42


class TestHedgingRetryingProtocol:
    def test_sync_context_manager_returns_self(self):
        retrying = HedgingRetrying(wait_none, max_hedge=1, max_tries=1, jitter=None)
        with retrying as entered:
            assert entered is retrying
            assert entered.call(lambda: "ok") == "ok"

    def test_async_context_manager_returns_self(self):
        async def main():
            retrying = HedgingRetrying(wait_none, max_hedge=1, max_tries=1, jitter=None)
            async with retrying as entered:
                assert entered is retrying
                return await entered.async_call(lambda: _value())

        async def _value():
            return "ok"

        assert asyncio.run(main()) == "ok"

    def test_call_refuses_a_coroutine_function(self):
        retrying = HedgingRetrying(wait_none, max_hedge=1, max_tries=1, jitter=None)

        async def target():
            return "ok"

        with pytest.raises(TypeError, match="async_call"):
            retrying.call(target)

    def test_call_forwards_arguments(self):
        retrying = HedgingRetrying(wait_none, max_hedge=1, max_tries=1, jitter=None)
        assert retrying.call(lambda a, b: a + b, 2, 3) == 5


class TestHedgeHandlerLists:
    def test_sync_accepts_a_list_of_handlers(self):
        seen = []

        result = hedge(
            lambda: "ok",
            wait_none,
            max_hedge=2,
            max_tries=1,
            jitter=None,
            on_hedge=[
                lambda d: seen.append(("a", d["hedge_count"])),
                lambda d: seen.append(("b", d["hedge_count"])),
            ],
        )

        assert result == "ok"
        assert seen == [("a", 1), ("b", 1), ("a", 2), ("b", 2)]

    def test_async_reports_each_hedge(self):
        seen = []

        async def target():
            return "ok"

        result = asyncio.run(
            hedge(
                target,
                wait_none,
                max_hedge=2,
                max_tries=1,
                jitter=None,
                on_hedge=lambda d: seen.append(d["hedge_count"]),
            )
        )

        assert result == "ok"
        assert seen == [1, 2]
