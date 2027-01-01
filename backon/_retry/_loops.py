from __future__ import annotations

import asyncio
import inspect
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as _FuturesTimeoutError

from backon._common import _check_hot_loop, _init_wait_gen, _next_wait, _now
from backon._context import _retry_context_manager
from backon._retry._decide import (
    _call_hdlrs,
    _call_hdlrs_async,
    _decide_outcome,
    _RetryAction,
)
from backon._state import (
    Attempt,
    AttemptTimeoutError,
    RetryCallState,
    RetryError,
    RetryState,
    TryAgain,
)


async def _try_again_exhausted_async(
    outcome, raise_on_giveup, state=None, on_giveup=(), retry_error_callback=None
):
    """The async twin of _try_again_exhausted: await the handlers."""
    error = RetryError(outcome)
    outcome.exception = error
    if state is not None:
        details = state.to_details()
        details["exception"] = error
        await _call_hdlrs_async(on_giveup, details)
        if retry_error_callback is not None:
            result = retry_error_callback(details)
            if inspect.isawaitable(result):
                return await result
            return result
    if raise_on_giveup:
        raise error
    return None


def _try_again_exhausted(
    outcome,
    raise_on_giveup,
    state=None,
    on_giveup=(),
    retry_error_callback=None,
    call_handlers=None,
):
    """TryAgain ran out of retries: report it like any other giveup.

    A giveup runs ``on_giveup`` and ``retry_error_callback``; running out of
    retries on TryAgain is a giveup, so it does the same.
    """
    error = RetryError(outcome)
    outcome.exception = error
    if state is not None:
        details = state.to_details()
        details["exception"] = error
        (call_handlers or _call_hdlrs)(on_giveup, details)
        if retry_error_callback is not None:
            return retry_error_callback(details)
    if raise_on_giveup:
        raise error
    return None


def _refresh_elapsed(state, call_state, start_time):
    """Record how long the attempt just finished actually took."""
    state.elapsed = _now() - start_time


def _retry_loop_sync(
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
    sleep,
    retry_error_callback,
    raise_on_giveup,
    max_time,
    wait_gen_kwargs,
    before=None,
    after=None,
    _holder=None,
    rate_limit=None,
    attempt_timeout=None,
    args=(),
    kwargs=None,
):
    state = RetryState(
        target=getattr(target, "__wrapped__", target),
        args=args,
        kwargs=kwargs or {},
    )
    start_time = _now()
    state.start_time = start_time
    call_state = RetryCallState(
        fn=target, start_time=start_time, args=args, kwargs=kwargs or {}
    )
    if _holder is not None:
        _holder["state"] = state
        _holder["call_state"] = call_state
    wait = _init_wait_gen(wait_gen, wait_gen_kwargs)

    while True:
        while rate_limit is not None and not rate_limit.acquire():
            wt = rate_limit.wait_time()
            _check_hot_loop()
            sleep(wt if wt > 0 else 0.001)
        state.tries += 1
        state.elapsed = _now() - start_time
        call_state.attempt_number = state.tries
        outcome = Attempt(tries=state.tries, elapsed=state.elapsed)

        with _retry_context_manager(state.tries):
            _call_hdlrs(on_attempt, state.to_details())
            _call_hdlrs(before, state.to_details())

            _exc = None
            try:
                if attempt_timeout is not None:
                    _executor = ThreadPoolExecutor(max_workers=1)
                    try:
                        _fut = _executor.submit(target)
                        try:
                            ret = _fut.result(timeout=attempt_timeout)
                        except _FuturesTimeoutError:
                            if _fut.done():
                                # the target itself raised TimeoutError, which is
                                # the same class as the future timeout on 3.11+
                                raise
                            _fut.cancel()
                            raise AttemptTimeoutError() from None
                    finally:
                        _executor.shutdown(wait=False)
                else:
                    ret = target()
            except TryAgain:
                _refresh_elapsed(state, call_state, start_time)
                outcome.exception = None
                outcome.value = None
                state.outcome = outcome
                call_state.outcome = outcome
                call_state.outcome_timestamp = _now()
                try:
                    seconds = _next_wait(wait, None, jitter, state.elapsed, max_time)
                except StopIteration:
                    return _try_again_exhausted(
                        outcome,
                        raise_on_giveup,
                        state,
                        on_giveup,
                        retry_error_callback,
                    )
                if stop(state):
                    return _try_again_exhausted(
                        outcome,
                        raise_on_giveup,
                        state,
                        on_giveup,
                        retry_error_callback,
                    )
                details = state.to_details()
                details["wait"] = seconds
                _call_hdlrs(before_sleep, details)
                _call_hdlrs(on_backoff, details)
                if seconds > 0:
                    _check_hot_loop()
                    sleep(seconds)
                    # idle_for is time spent waiting, not total elapsed (#33)
                    state.idle_for += seconds
                    call_state.idle_for += seconds
                continue
            except Exception as exc:
                _refresh_elapsed(state, call_state, start_time)
                _exc = exc
                outcome.exception = exc
                outcome.value = None
                state.outcome = outcome
                call_state.outcome = outcome
                call_state.outcome_timestamp = _now()
                _call_hdlrs(after, state.to_details())

                outcome_data = _decide_outcome(
                    state,
                    call_state,
                    wait,
                    condition,
                    stop,
                    jitter,
                    max_time,
                    exc,
                    None,
                )
                (
                    action,
                    seconds,
                    details,
                    use_retry_cb,
                    suppress_context,
                    not_retryable,
                ) = outcome_data
            else:
                _refresh_elapsed(state, call_state, start_time)
                outcome.value = ret
                outcome.exception = None
                state.outcome = outcome
                call_state.outcome = outcome
                call_state.outcome_timestamp = _now()
                _call_hdlrs(after, state.to_details())

                outcome_data = _decide_outcome(
                    state,
                    call_state,
                    wait,
                    condition,
                    stop,
                    jitter,
                    max_time,
                    None,
                    ret,
                )
                (
                    action,
                    seconds,
                    details,
                    use_retry_cb,
                    suppress_context,
                    not_retryable,
                ) = outcome_data

            if action == _RetryAction.SUCCESS:
                _call_hdlrs(on_success, details)
                return ret
            if action == _RetryAction.RETRY:
                _call_hdlrs(before_sleep, details)
                _call_hdlrs(on_backoff, details)
                if seconds > 0:
                    _check_hot_loop()
                    sleep(seconds)
                    # idle_for is time spent waiting, not total elapsed (#33);
                    # _decide_outcome already credited call_state.idle_for here
                    state.idle_for += seconds
                continue
            if _exc is not None:
                if not_retryable:
                    raise _exc
                _call_hdlrs(on_giveup, details)
                if use_retry_cb and retry_error_callback is not None:
                    return retry_error_callback(details)
                if raise_on_giveup:
                    if suppress_context:
                        raise _exc from None
                    raise _exc
                return None
            _call_hdlrs(on_giveup, details)
            return ret


async def _retry_loop_async(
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
    sleep,
    retry_error_callback,
    raise_on_giveup,
    max_time,
    wait_gen_kwargs,
    before=None,
    after=None,
    _holder=None,
    rate_limit=None,
    attempt_timeout=None,
    args=(),
    kwargs=None,
):
    state = RetryState(
        target=getattr(target, "__wrapped__", target),
        args=args,
        kwargs=kwargs or {},
    )
    start_time = _now()
    state.start_time = start_time
    call_state = RetryCallState(
        fn=target, start_time=start_time, args=args, kwargs=kwargs or {}
    )
    if _holder is not None:
        _holder["state"] = state
        _holder["call_state"] = call_state
    wait = _init_wait_gen(wait_gen, wait_gen_kwargs)

    while True:
        while rate_limit is not None and not rate_limit.acquire():
            wt = rate_limit.wait_time()
            _check_hot_loop()
            await sleep(wt if wt > 0 else 0.001)
        state.tries += 1
        state.elapsed = _now() - start_time
        call_state.attempt_number = state.tries
        outcome = Attempt(tries=state.tries, elapsed=state.elapsed)

        with _retry_context_manager(state.tries):
            await _call_hdlrs_async(on_attempt, state.to_details())
            await _call_hdlrs_async(before, state.to_details())

            _exc = None
            try:
                if attempt_timeout is not None:
                    try:
                        ret = await asyncio.wait_for(target(), timeout=attempt_timeout)
                    except asyncio.TimeoutError:
                        raise AttemptTimeoutError() from None
                else:
                    ret = await target()
            except TryAgain:
                _refresh_elapsed(state, call_state, start_time)
                outcome.exception = None
                outcome.value = None
                state.outcome = outcome
                call_state.outcome = outcome
                call_state.outcome_timestamp = _now()
                try:
                    seconds = _next_wait(wait, None, jitter, state.elapsed, max_time)
                except StopIteration:
                    return await _try_again_exhausted_async(
                        outcome,
                        raise_on_giveup,
                        state,
                        on_giveup,
                        retry_error_callback,
                    )
                if stop(state):
                    return await _try_again_exhausted_async(
                        outcome,
                        raise_on_giveup,
                        state,
                        on_giveup,
                        retry_error_callback,
                    )
                details = state.to_details()
                details["wait"] = seconds
                await _call_hdlrs_async(before_sleep, details)
                await _call_hdlrs_async(on_backoff, details)
                if seconds > 0:
                    _check_hot_loop()
                    await sleep(seconds)
                    # idle_for is time spent waiting, not total elapsed (#33)
                    state.idle_for += seconds
                    call_state.idle_for += seconds
                continue
            except Exception as exc:
                _refresh_elapsed(state, call_state, start_time)
                _exc = exc
                outcome.exception = exc
                outcome.value = None
                state.outcome = outcome
                call_state.outcome = outcome
                call_state.outcome_timestamp = _now()
                await _call_hdlrs_async(after, state.to_details())

                outcome_data = _decide_outcome(
                    state,
                    call_state,
                    wait,
                    condition,
                    stop,
                    jitter,
                    max_time,
                    exc,
                    None,
                )
                (
                    action,
                    seconds,
                    details,
                    use_retry_cb,
                    suppress_context,
                    not_retryable,
                ) = outcome_data
            else:
                _refresh_elapsed(state, call_state, start_time)
                outcome.value = ret
                outcome.exception = None
                state.outcome = outcome
                call_state.outcome = outcome
                call_state.outcome_timestamp = _now()
                await _call_hdlrs_async(after, state.to_details())

                outcome_data = _decide_outcome(
                    state,
                    call_state,
                    wait,
                    condition,
                    stop,
                    jitter,
                    max_time,
                    None,
                    ret,
                )
                (
                    action,
                    seconds,
                    details,
                    use_retry_cb,
                    suppress_context,
                    not_retryable,
                ) = outcome_data

            if action == _RetryAction.SUCCESS:
                await _call_hdlrs_async(on_success, details)
                return ret
            if action == _RetryAction.RETRY:
                await _call_hdlrs_async(before_sleep, details)
                await _call_hdlrs_async(on_backoff, details)
                if seconds > 0:
                    _check_hot_loop()
                    await sleep(seconds)
                    # idle_for is time spent waiting, not total elapsed (#33);
                    # _decide_outcome already credited call_state.idle_for here
                    state.idle_for += seconds
                continue
            if _exc is not None:
                if not_retryable:
                    raise _exc
                await _call_hdlrs_async(on_giveup, details)
                if use_retry_cb and retry_error_callback is not None:
                    return retry_error_callback(details)
                if raise_on_giveup:
                    if suppress_context:
                        raise _exc from None
                    raise _exc
                return None
            await _call_hdlrs_async(on_giveup, details)
            return ret
