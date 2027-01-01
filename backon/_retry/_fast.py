from __future__ import annotations

import asyncio
import time as time_module

from backon._common import (
    _apply_test_overrides,
    _check_hot_loop,
    _init_wait_gen,
    _is_custom_wait,
    _next_wait,
    _now,
    is_enabled,
)
from backon._context import _retry_context_manager
from backon._retry._helpers import _make_default_stop
from backon._retry._loops import _retry_loop_async, _retry_loop_sync
from backon._state import RetryError, TryAgain


def _try_again_exhausted(outcome, raise_on_giveup):
    """TryAgain ran out of retries: honour raise_on_giveup like any other giveup."""
    error = RetryError(outcome)
    if raise_on_giveup:
        raise error
    # keep the failure visible in the outcome for callers that inspect it
    outcome.exception = error
    return None


class _FastOutcome:
    __slots__ = ("exception", "not_retryable", "tries", "value", "wait")

    def __init__(self):
        self.exception = None
        self.not_retryable = False
        self.tries = 0
        self.value = None
        self.wait = 0.0


class _FastState:
    __slots__ = ("elapsed", "idle_for", "outcome", "start_time", "target", "tries")

    def __init__(self):
        self.tries = 0
        self.elapsed = 0.0
        self.idle_for = 0.0
        self.start_time = 0.0
        self.target = None
        self.outcome = _FastOutcome()


def _is_fast_path(
    condition,
    stop,
    on_success,
    on_backoff,
    on_giveup,
    on_attempt,
    before_sleep,
    before,
    after,
    retry_error_callback,
    _holder,
    jitter,
    rate_limit,
    attempt_timeout,
):
    if on_success:
        return False
    if on_backoff:
        return False
    if on_giveup:
        return False
    if on_attempt:
        return False
    if before_sleep:
        return False
    if before:
        return False
    if after:
        return False
    if retry_error_callback:
        return False
    if _holder is not None:
        return False
    if jitter is not None:
        return False
    if rate_limit is not None:
        return False
    return attempt_timeout is None


def _retry_fast_sync(
    target,
    wait_gen,
    condition,
    stop,
    jitter,
    max_time,
    wait_gen_kwargs,
    sleep,
    raise_on_giveup=True,
):
    state = _FastState()
    start_time = _now()
    state.start_time = start_time
    state.target = target
    wait = _init_wait_gen(wait_gen, wait_gen_kwargs)

    while True:
        state.tries += 1
        state.outcome.tries = state.tries
        state.elapsed = _now() - start_time

        exc = None
        try:
            with _retry_context_manager(state.tries):
                ret = target()
            state.elapsed = _now() - start_time
        except TryAgain:
            state.elapsed = _now() - start_time
            state.outcome.exception = None
            state.outcome.value = None
            try:
                seconds = _next_wait(wait, None, jitter, state.elapsed, max_time)
            except StopIteration:
                return _try_again_exhausted(state.outcome, raise_on_giveup)
            state.outcome.wait = seconds
            if stop(state):
                return _try_again_exhausted(state.outcome, raise_on_giveup)
            if seconds > 0:
                _check_hot_loop()
                sleep(seconds)
                state.idle_for += seconds
            continue
        except Exception as e:
            state.elapsed = _now() - start_time
            exc = e
            state.outcome.exception = e
            state.outcome.value = None
        else:
            state.outcome.value = ret
            state.outcome.exception = None

        if exc is not None:
            result = condition(state)
            if _is_custom_wait(result):
                seconds = float(result)
            elif not result:
                if state.outcome.not_retryable or raise_on_giveup:
                    raise exc
                return None
            else:
                seconds = None
        else:
            result = condition(state)
            if _is_custom_wait(result):
                seconds = float(result)
            elif not result:
                return ret
            else:
                seconds = None

        exhausted = False
        if seconds is None:
            try:
                seconds = _next_wait(
                    wait,
                    exc if exc is not None else ret,
                    jitter,
                    state.elapsed,
                    max_time,
                )
            except StopIteration:
                exhausted = True
                seconds = 0.0
        state.outcome.wait = seconds

        if stop(state):
            if exc is not None:
                if raise_on_giveup:
                    raise exc
                return None
            return ret

        if exhausted:
            if exc is not None:
                if raise_on_giveup:
                    raise exc from None
                return None
            return ret

        if seconds > 0:
            _check_hot_loop()
            sleep(seconds)
            state.idle_for += seconds


async def _retry_fast_async(
    target,
    wait_gen,
    condition,
    stop,
    jitter,
    max_time,
    wait_gen_kwargs,
    sleep,
    raise_on_giveup=True,
):
    state = _FastState()
    start_time = _now()
    state.start_time = start_time
    state.target = target
    wait = _init_wait_gen(wait_gen, wait_gen_kwargs)

    while True:
        state.tries += 1
        state.outcome.tries = state.tries
        state.elapsed = _now() - start_time

        exc = None
        try:
            with _retry_context_manager(state.tries):
                ret = await target()
        except TryAgain:
            state.elapsed = _now() - start_time
            state.outcome.exception = None
            state.outcome.value = None
            try:
                seconds = _next_wait(wait, None, jitter, state.elapsed, max_time)
            except StopIteration:
                return _try_again_exhausted(state.outcome, raise_on_giveup)
            state.outcome.wait = seconds
            if stop(state):
                return _try_again_exhausted(state.outcome, raise_on_giveup)
            if seconds > 0:
                _check_hot_loop()
                await sleep(seconds)
                state.idle_for += seconds
            continue
        except Exception as e:
            state.elapsed = _now() - start_time
            exc = e
            state.outcome.exception = e
            state.outcome.value = None
        else:
            state.outcome.value = ret
            state.outcome.exception = None

        if exc is not None:
            result = condition(state)
            if _is_custom_wait(result):
                seconds = float(result)
            elif not result:
                if state.outcome.not_retryable or raise_on_giveup:
                    raise exc
                return None
            else:
                seconds = None
        else:
            result = condition(state)
            if _is_custom_wait(result):
                seconds = float(result)
            elif not result:
                return ret
            else:
                seconds = None

        exhausted = False
        if seconds is None:
            try:
                seconds = _next_wait(
                    wait,
                    exc if exc is not None else ret,
                    jitter,
                    state.elapsed,
                    max_time,
                )
            except StopIteration:
                exhausted = True
                seconds = 0.0
        state.outcome.wait = seconds

        if stop(state):
            if exc is not None:
                if raise_on_giveup:
                    raise exc
                return None
            return ret

        if exhausted:
            if exc is not None:
                if raise_on_giveup:
                    raise exc from None
                return None
            return ret

        if seconds > 0:
            _check_hot_loop()
            await sleep(seconds)
            state.idle_for += seconds


def _retry_fast_sync_inner(
    target,
    wait_gen,
    *,
    condition=None,
    stop=None,
    jitter=None,
    on_success=None,
    on_backoff=None,
    on_giveup=None,
    on_attempt=None,
    before_sleep=None,
    sleep=None,
    retry_error_callback=None,
    raise_on_giveup=True,
    max_time=None,
    wait_gen_kwargs=None,
    max_tries=None,
    before=None,
    after=None,
    _holder=None,
    rate_limit=None,
    attempt_timeout=None,
    args=(),
    kwargs=None,
):
    if not is_enabled():
        return target()

    if wait_gen_kwargs is None:
        wait_gen_kwargs = {}

    if _is_fast_path(
        condition,
        stop,
        on_success,
        on_backoff,
        on_giveup,
        on_attempt,
        before_sleep,
        before,
        after,
        retry_error_callback,
        _holder,
        jitter,
        rate_limit,
        attempt_timeout,
    ):
        max_tries, max_time = _apply_test_overrides(max_tries, max_time)
        if stop is None:
            stop = _make_default_stop(max_tries, max_time)
        _sleep = sleep or time_module.sleep
        return _retry_fast_sync(
            target,
            wait_gen,
            condition,
            stop,
            jitter,
            max_time,
            wait_gen_kwargs,
            _sleep,
            raise_on_giveup=raise_on_giveup,
        )

    max_tries, max_time = _apply_test_overrides(max_tries, max_time)
    if stop is None:
        stop = _make_default_stop(max_tries, max_time)
    _sleep = sleep or time_module.sleep

    return _retry_loop_sync(
        target,
        wait_gen,
        condition,
        stop,
        jitter,
        on_success,
        on_backoff,
        on_giveup,
        on_attempt,
        before_sleep,
        _sleep,
        retry_error_callback,
        raise_on_giveup,
        max_time,
        wait_gen_kwargs,
        before=before,
        after=after,
        _holder=_holder,
        rate_limit=rate_limit,
        attempt_timeout=attempt_timeout,
        args=args,
        kwargs=kwargs,
    )


async def _retry_fast_async_inner(
    target,
    wait_gen,
    *,
    condition=None,
    stop=None,
    jitter=None,
    on_success=None,
    on_backoff=None,
    on_giveup=None,
    on_attempt=None,
    before_sleep=None,
    sleep=None,
    retry_error_callback=None,
    raise_on_giveup=True,
    max_time=None,
    wait_gen_kwargs=None,
    max_tries=None,
    before=None,
    after=None,
    _holder=None,
    rate_limit=None,
    attempt_timeout=None,
    args=(),
    kwargs=None,
):
    if not is_enabled():
        return await target()

    if wait_gen_kwargs is None:
        wait_gen_kwargs = {}

    if _is_fast_path(
        condition,
        stop,
        on_success,
        on_backoff,
        on_giveup,
        on_attempt,
        before_sleep,
        before,
        after,
        retry_error_callback,
        _holder,
        jitter,
        rate_limit,
        attempt_timeout,
    ):
        max_tries, max_time = _apply_test_overrides(max_tries, max_time)
        if stop is None:
            stop = _make_default_stop(max_tries, max_time)
        _sleep = sleep or asyncio.sleep
        return await _retry_fast_async(
            target,
            wait_gen,
            condition,
            stop,
            jitter,
            max_time,
            wait_gen_kwargs,
            _sleep,
            raise_on_giveup=raise_on_giveup,
        )

    max_tries, max_time = _apply_test_overrides(max_tries, max_time)
    if stop is None:
        stop = _make_default_stop(max_tries, max_time)
    _sleep = sleep or asyncio.sleep

    return await _retry_loop_async(
        target,
        wait_gen,
        condition,
        stop,
        jitter,
        on_success,
        on_backoff,
        on_giveup,
        on_attempt,
        before_sleep,
        _sleep,
        retry_error_callback,
        raise_on_giveup,
        max_time,
        wait_gen_kwargs,
        before=before,
        after=after,
        _holder=_holder,
        rate_limit=rate_limit,
        attempt_timeout=attempt_timeout,
        args=args,
        kwargs=kwargs,
    )
