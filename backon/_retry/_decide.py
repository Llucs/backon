from __future__ import annotations

import inspect
from enum import Enum, auto

from backon._common import _is_custom_wait, _next_wait
from backon._state import AttemptTimeoutError


class _RetryAction(Enum):
    GIVEUP = auto()
    SUCCESS = auto()
    RETRY = auto()


def _call_hdlrs(hdlrs, details):
    if hdlrs:
        for h in hdlrs:
            result = h(details)
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise TypeError(
                    f"handler {getattr(h, '__name__', h)!r} is asynchronous and cannot "
                    "be awaited inside the synchronous retry loop; use a synchronous "
                    "handler, or retry an async function"
                )


async def _call_hdlrs_async(handlers, details):
    if handlers:
        for handler in handlers:
            result = handler(details)
            if inspect.isawaitable(result):
                await result


def _decide_outcome(
    state,
    call_state,
    wait,
    condition,
    stop,
    jitter,
    max_time,
    exc,
    ret,
):
    details = state.to_details()

    if exc is not None:
        details["exception"] = exc

        if isinstance(exc, AttemptTimeoutError):
            if stop(state):
                return (_RetryAction.GIVEUP, None, details, True, True, False)
            try:
                seconds = _next_wait(wait, exc, jitter, state.elapsed, max_time)
            except StopIteration:
                return (_RetryAction.GIVEUP, None, details, False, True, False)
            state.outcome.wait = seconds
            if stop(state):
                return (_RetryAction.GIVEUP, None, details, True, True, False)
            call_state.upcoming_sleep = seconds
            details["wait"] = seconds
            call_state.idle_for = call_state.idle_for + seconds
            return (_RetryAction.RETRY, seconds, details, True, False, False)

        _condition_result = condition(state)
        if _is_custom_wait(_condition_result):
            seconds = float(_condition_result)
            state.outcome.wait = seconds
            if stop(state):
                return (_RetryAction.GIVEUP, None, details, True, True, False)
            call_state.upcoming_sleep = seconds
            details["wait"] = seconds
            call_state.idle_for = call_state.idle_for + seconds
            return (_RetryAction.RETRY, seconds, details, True, False, False)
        if _condition_result:
            try:
                seconds = _next_wait(wait, exc, jitter, state.elapsed, max_time)
            except StopIteration:
                return (_RetryAction.GIVEUP, None, details, False, True, False)
            state.outcome.wait = seconds
            if stop(state):
                return (_RetryAction.GIVEUP, None, details, True, True, False)
            call_state.upcoming_sleep = seconds
            details["wait"] = seconds
            call_state.idle_for = call_state.idle_for + seconds
            return (_RetryAction.RETRY, seconds, details, True, False, False)
        not_retryable = bool(getattr(state.outcome, "not_retryable", False))
        return (_RetryAction.GIVEUP, None, details, True, False, not_retryable)

    if ret is not None:
        details["value"] = ret

    _condition_result = condition(state)
    if _is_custom_wait(_condition_result):
        seconds = float(_condition_result)
        state.outcome.wait = seconds
        if stop(state):
            return (_RetryAction.GIVEUP, None, details, True, False, False)
        call_state.upcoming_sleep = seconds
        details["wait"] = seconds
        call_state.idle_for = call_state.idle_for + seconds
        return (_RetryAction.RETRY, seconds, details, True, False, False)
    if _condition_result:
        try:
            seconds = _next_wait(wait, ret, jitter, state.elapsed, max_time)
        except StopIteration:
            return (_RetryAction.GIVEUP, None, details, True, False, False)
        state.outcome.wait = seconds
        if stop(state):
            return (_RetryAction.GIVEUP, None, details, True, False, False)
        call_state.upcoming_sleep = seconds
        details["wait"] = seconds
        call_state.idle_for = call_state.idle_for + seconds
        return (_RetryAction.RETRY, seconds, details, True, False, False)
    return (_RetryAction.SUCCESS, None, details, True, False, False)
