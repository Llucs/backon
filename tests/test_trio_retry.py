"""Real trio runs against the trio retry implementation.

`backon._trio` is the trio-native retry loop used when no asyncio loop is
running. These tests drive it under `trio.run` instead of simulating trio.
"""

from __future__ import annotations

import pytest

trio = pytest.importorskip("trio")

import backon  # noqa: E402
from backon._trio import (  # noqa: E402
    _call_handlers,
    _ensure_trio_coroutine,
    _ensure_trio_coroutines,
    _unwrap,
    retry_exception,
    retry_predicate,
)


def no_sleep():
    async def _sleep(seconds):
        return None

    return _sleep


async def _noop(*args, **kwargs):
    return None


def run_predicate(target, wait_gen=backon.constant, **overrides):
    options = {
        "max_tries": 3,
        "max_time": None,
        "jitter": None,
        "on_success": [],
        "on_backoff": [],
        "on_giveup": [],
        "on_attempt": [],
        "sleep": no_sleep(),
        "wait_gen_kwargs": {"interval": 0.0},
    }
    options.update(overrides)
    return retry_predicate(
        target, wait_gen, options.pop("predicate", operator_not), **options
    )


def run_exception(target, wait_gen=backon.constant, **overrides):
    options = {
        "max_tries": 3,
        "max_time": None,
        "jitter": None,
        "giveup": lambda exc: False,
        "on_success": [],
        "on_backoff": [],
        "on_giveup": [],
        "on_attempt": [],
        "raise_on_giveup": True,
        "sleep": no_sleep(),
        "wait_gen_kwargs": {"interval": 0.0},
    }
    options.update(overrides)
    return retry_exception(
        target, wait_gen, options.pop("exception", ValueError), **options
    )


def operator_not(value):
    return not value


class TestEnsureHelpers:
    def test_a_plain_function_becomes_a_coroutine_function(self):
        def sync_handler(details):
            return details

        wrapped = _ensure_trio_coroutine(sync_handler)
        assert wrapped is not sync_handler

        async def main():
            return await wrapped("details")

        assert trio.run(main) == "details"
        assert len(_ensure_trio_coroutines([sync_handler])) == 1

    def test_a_coroutine_function_is_returned_unchanged(self):
        async def handler(details):
            return details

        assert _ensure_trio_coroutine(handler) is handler
        assert _ensure_trio_coroutines([handler]) == [handler]

    def test_staticmethod_is_unwrapped(self):
        def target():
            return 1

        assert _unwrap(staticmethod(target)) is target
        assert _unwrap(target) is target

    def test_call_handlers_builds_the_details_dict(self):
        seen = []

        async def handler(details):
            seen.append(details)

        async def main():
            await _call_handlers(
                [handler],
                target="target",
                args=(1,),
                kwargs={"a": 2},
                tries=3,
                elapsed=0.5,
                extra="value",
            )

        trio.run(main)
        assert seen == [
            {
                "target": "target",
                "args": (1,),
                "kwargs": {"a": 2},
                "tries": 3,
                "elapsed": 0.5,
                "extra": "value",
            }
        ]


class TestRetryPredicate:
    def test_success_on_the_first_try(self):
        calls = []

        async def target():
            calls.append(1)
            return "ok"

        async def main():
            return await run_predicate(target)()

        assert trio.run(main) == "ok"
        assert calls == [1]

    def test_retries_until_the_predicate_is_false(self):
        values = iter(["bad", "bad", "good"])

        async def target():
            return next(values)

        async def main():
            return await run_predicate(
                target, max_tries=5, predicate=lambda value: value == "bad"
            )()

        assert trio.run(main) == "good"

    def test_gives_up_at_max_tries(self):
        giveups = []

        async def target():
            return "bad"

        async def main():
            return await run_predicate(
                target,
                max_tries=2,
                predicate=lambda value: value == "bad",
                on_giveup=[lambda details: giveups.append(details)],
            )()

        assert trio.run(main) == "bad"
        assert len(giveups) == 1

    def test_gives_up_when_max_time_is_spent(self):
        async def target():
            return "bad"

        async def main():
            return await run_predicate(target, max_tries=100, max_time=0.0)()

        assert trio.run(main) == "bad"

    def test_a_wait_generator_that_stops_ends_the_retries(self):
        class Once:
            def __call__(self, **kwargs):
                return self

            def next(self, send_value=None):
                raise StopIteration

        async def target():
            return "bad"

        async def main():
            return await run_predicate(target, wait_gen=Once(), max_tries=10)()

        assert trio.run(main) == "bad"

    def test_attempt_timeout_is_retried_then_given_up(self):
        attempts = []

        async def target():
            attempts.append(1)
            await trio.sleep(0.05)
            return "ok"

        async def main():
            return await run_predicate(target, max_tries=2, attempt_timeout=0.001)()

        assert trio.run(main) is None
        assert len(attempts) == 2

    def test_attempt_timeout_that_fits_returns_the_value(self):
        async def target():
            return "ok"

        async def main():
            return await run_predicate(target, attempt_timeout=1.0)()

        assert trio.run(main) == "ok"

    def test_attempt_timeout_stops_when_the_wait_generator_is_exhausted(self):
        class Once:
            def __call__(self, **kwargs):
                return self

            def next(self, send_value=None):
                raise StopIteration

        async def target():
            await trio.sleep(0.05)
            return "ok"

        async def main():
            return await run_predicate(
                target, wait_gen=Once(), max_tries=10, attempt_timeout=0.001
            )()

        assert trio.run(main) is None

    def test_a_sync_handler_is_awaited_wrapped(self):
        seen = []

        async def target():
            return "bad"

        async def main():
            return await run_predicate(
                target,
                max_tries=2,
                predicate=lambda value: value == "bad",
                on_backoff=[lambda details: seen.append(details["wait"])],
            )()

        trio.run(main)
        assert seen == [0.0]

    def test_disabled_retries_call_the_target_once(self):
        calls = []

        async def target():
            calls.append(1)
            return "bad"

        backon.disable()
        try:

            async def main():
                return await run_predicate(target, max_tries=5)()

            assert trio.run(main) == "bad"
        finally:
            backon.enable()

        assert calls == [1]

    def test_a_staticmethod_target_is_unwrapped(self):
        class Holder:
            @staticmethod
            async def target():
                return "ok"

        async def main():
            return await run_predicate(Holder.target)()

        assert trio.run(main) == "ok"


class TestRetryException:
    def test_returns_the_value_when_the_call_succeeds(self):
        async def target():
            return "ok"

        async def main():
            return await run_exception(target)()

        assert trio.run(main) == "ok"

    def test_retries_the_listed_exception_then_succeeds(self):
        attempts = []

        async def target():
            attempts.append(1)
            if len(attempts) < 3:
                raise ValueError("boom")
            return "ok"

        async def main():
            return await run_exception(target, max_tries=5)()

        assert trio.run(main) == "ok"
        assert len(attempts) == 3

    def test_an_unlisted_exception_propagates(self):
        async def target():
            raise TypeError("nope")

        async def main():
            return await run_exception(target, max_tries=5)()

        with pytest.raises(TypeError):
            trio.run(main)

    def test_giveup_raises_the_original_error(self):
        async def target():
            raise ValueError("boom")

        async def main():
            return await run_exception(target, giveup=lambda exc: True)()

        with pytest.raises(ValueError, match="boom"):
            trio.run(main)

    def test_giveup_without_raising_returns_none(self):
        async def target():
            raise ValueError("boom")

        async def main():
            return await run_exception(
                target, giveup=lambda exc: True, raise_on_giveup=False
            )()

        assert trio.run(main) is None

    def test_max_tries_exhausted_raises(self):
        async def target():
            raise ValueError("boom")

        async def main():
            return await run_exception(target, max_tries=2)()

        with pytest.raises(ValueError, match="boom"):
            trio.run(main)

    def test_max_time_exhausted_stops(self):
        attempts = []

        async def target():
            attempts.append(1)
            raise ValueError("boom")

        async def main():
            return await run_exception(target, max_tries=100, max_time=0.0)()

        with pytest.raises(ValueError):
            trio.run(main)
        assert attempts == [1]

    def test_a_custom_wait_from_giveup_is_used(self):
        sleeps = []

        async def target():
            raise ValueError("boom")

        async def sleep(seconds):
            sleeps.append(seconds)

        async def main():
            return await run_exception(
                target,
                giveup=lambda exc: 0.25,
                sleep=sleep,
                max_tries=2,
            )()

        with pytest.raises(ValueError):
            trio.run(main)
        assert sleeps == [0.25]

    def test_a_wait_generator_that_stops_raises_without_context(self):
        class Once:
            def __call__(self, **kwargs):
                return self

            def next(self, send_value=None):
                raise StopIteration

        async def target():
            raise ValueError("boom")

        async def main():
            return await run_exception(target, wait_gen=Once(), max_tries=10)()

        with pytest.raises(ValueError, match="boom"):
            trio.run(main)

    def test_attempt_timeout_gives_up_after_max_tries(self):
        attempts = []

        async def target():
            attempts.append(1)
            await trio.sleep(0.05)
            return "ok"

        async def main():
            return await run_exception(target, max_tries=2, attempt_timeout=0.001)()

        with pytest.raises(trio.TooSlowError):
            trio.run(main)
        assert len(attempts) == 2

    def test_attempt_timeout_without_raising_returns_none(self):
        async def target():
            await trio.sleep(0.05)
            return "ok"

        async def main():
            return await run_exception(
                target, max_tries=1, attempt_timeout=0.001, raise_on_giveup=False
            )()

        assert trio.run(main) is None

    def test_attempt_timeout_retries_when_the_wait_generator_stops(self):
        class Once:
            def __call__(self, **kwargs):
                return self

            def next(self, send_value=None):
                raise StopIteration

        async def target():
            await trio.sleep(0.05)
            return "ok"

        async def main():
            return await run_exception(
                target, wait_gen=Once(), max_tries=10, attempt_timeout=0.001
            )()

        with pytest.raises(trio.TooSlowError):
            trio.run(main)

    def test_a_sync_giveup_is_awaited_wrapped(self):
        seen = []

        def giveup(exc):
            seen.append(exc)
            return True

        async def target():
            raise ValueError("boom")

        async def main():
            return await run_exception(target, giveup=giveup)()

        with pytest.raises(ValueError):
            trio.run(main)
        assert len(seen) == 1

    def test_disabled_retries_call_the_target_once(self):
        calls = []

        async def target():
            calls.append(1)
            raise ValueError("boom")

        backon.disable()
        try:

            async def main():
                return await run_exception(target, max_tries=5)()

            with pytest.raises(ValueError):
                trio.run(main)
        finally:
            backon.enable()

        assert calls == [1]


class TestTrioNotInstalled:
    def test_both_entry_points_refuse_to_run(self, monkeypatch):
        import importlib
        import sys

        import backon._trio as trio_module

        monkeypatch.setitem(sys.modules, "trio", None)
        try:
            reloaded = importlib.reload(trio_module)
            assert reloaded._trio_available is False

            async def target():
                return "ok"

            with pytest.raises(RuntimeError, match="trio is not installed"):
                reloaded.retry_predicate(
                    target,
                    backon.constant,
                    lambda value: True,
                    max_tries=1,
                    max_time=None,
                    jitter=None,
                    on_success=[],
                    on_backoff=[],
                    on_giveup=[],
                    on_attempt=[],
                    sleep=no_sleep(),
                    wait_gen_kwargs={},
                )

            with pytest.raises(RuntimeError, match="trio is not installed"):
                reloaded.retry_exception(
                    target,
                    backon.constant,
                    ValueError,
                    max_tries=1,
                    max_time=None,
                    jitter=None,
                    giveup=lambda exc: False,
                    on_success=[],
                    on_backoff=[],
                    on_giveup=[],
                    on_attempt=[],
                    raise_on_giveup=True,
                    sleep=no_sleep(),
                    wait_gen_kwargs={},
                )
        finally:
            monkeypatch.undo()
            importlib.reload(trio_module)


class TestPredicateWaitGeneratorExhaustion:
    def test_a_wait_generator_that_stops_reports_the_last_value(self):
        class Once:
            def __call__(self, **kwargs):
                return self

            def next(self, send_value=None):
                raise StopIteration

        giveups = []

        async def target():
            return "bad"

        async def main():
            return await run_predicate(
                target,
                wait_gen=Once(),
                max_tries=10,
                predicate=lambda value: value == "bad",
                on_giveup=[lambda details: giveups.append(details)],
            )()

        assert trio.run(main) == "bad"
        assert giveups[0]["value"] == "bad"


class TestQuietGiveupPaths:
    def test_timeout_without_raising_returns_none_when_the_wait_stops(self):
        class Once:
            def __call__(self, **kwargs):
                return self

            def next(self, send_value=None):
                raise StopIteration

        async def target():
            await trio.sleep(0.05)
            return "ok"

        async def main():
            return await run_exception(
                target,
                wait_gen=Once(),
                max_tries=10,
                attempt_timeout=0.001,
                raise_on_giveup=False,
            )()

        assert trio.run(main) is None

    def test_max_tries_exhausted_returns_none_when_not_raising(self):
        async def target():
            raise ValueError("boom")

        async def main():
            return await run_exception(target, max_tries=2, raise_on_giveup=False)()

        assert trio.run(main) is None
