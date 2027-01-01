from __future__ import annotations

import functools
import inspect
import logging
import threading
import time as time_module
from datetime import timedelta
from typing import Any


def _default_async_sleep(seconds):
    """asyncio.sleep when a loop is running, trio.sleep otherwise."""
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        try:
            import trio
        except ImportError:
            return asyncio.sleep(seconds)
        return trio.sleep(seconds)
    return asyncio.sleep(seconds)


_logger = logging.getLogger("backon")
_logger.addHandler(logging.NullHandler())

_GLOBAL_ENABLED = True

_TEST_CONFIG: dict[str, Any] = {
    "max_retries": None,
    "backoff_multiplier": 1.0,
    "max_backoff": None,
}


def disable():
    global _GLOBAL_ENABLED
    _GLOBAL_ENABLED = False


def enable():
    global _GLOBAL_ENABLED
    _GLOBAL_ENABLED = True


def is_enabled():
    return _GLOBAL_ENABLED


def _maybe_call(f, *args, **kwargs):
    if callable(f):
        try:
            return f(*args, **kwargs)
        except TypeError as e:
            # Only catch TypeError caused by the value not being callable
            # with the given arguments. Legitimate errors from the called
            # function should propagate.
            err_msg = str(e)
            if "required positional argument" in err_msg or "takes " in err_msg:
                return f
            raise
    return f


def _wait_gen_kwargs_error(wait_gen, kwargs, exc):
    """Explain a rejected wait-generator kwarg instead of the class name (#53)."""
    name = getattr(wait_gen, "__name__", type(wait_gen).__name__)
    try:
        params = inspect.signature(wait_gen).parameters
        accepted = sorted(p for p in params if p != "self")
    except (TypeError, ValueError):
        accepted = []
    hint = ""
    retry_level = sorted(
        set(kwargs)
        & {"condition", "stop", "name", "max_tries", "max_time", "giveup", "predicate"}
    )
    if retry_level:
        hint = (
            f" {', '.join(retry_level)} belong to the retry call, not to the wait"
            " generator."
        )
    return (
        f"{name}() rejected {', '.join(sorted(kwargs))}: {exc}. "
        f"Accepted wait generator parameters: {', '.join(accepted) or 'none'}.{hint}"
    )


def _init_wait_gen(wait_gen, wait_gen_kwargs):
    kwargs = {k: _maybe_call(v) for k, v in wait_gen_kwargs.items()}
    try:
        return wait_gen(**kwargs)
    except TypeError as exc:
        raise TypeError(_wait_gen_kwargs_error(wait_gen, kwargs, exc)) from exc


def _next_wait(wait, send_value, jitter, elapsed, max_time):
    value = wait.next(send_value)
    seconds = jitter(value) if jitter is not None else value

    seconds *= _TEST_CONFIG["backoff_multiplier"]

    max_backoff = _TEST_CONFIG.get("max_backoff")
    if max_backoff is not None:
        seconds = min(seconds, max_backoff)

    if max_time is not None:
        if callable(max_time):
            max_time = max_time()
        if isinstance(max_time, timedelta):
            max_time = max_time.total_seconds()
        seconds = min(seconds, max_time - elapsed)

    return seconds


def _apply_test_overrides(max_tries=None, max_time=None):
    tc = _TEST_CONFIG
    if tc["max_retries"] is not None:
        max_tries = tc["max_retries"]
    return max_tries, max_time


def _prepare_logger(logger):
    if isinstance(logger, str):
        logger = logging.getLogger(logger)
    return logger


class _LazyLogHandler:
    __slots__ = ("_factory", "_handler")

    def __init__(self, handler, logger, log_level):
        self._handler = None
        self._factory = lambda: functools.partial(
            handler, logger=logger, log_level=log_level
        )

    def __call__(self, details):
        if self._handler is None:
            self._handler = self._factory()
        self._handler(details)


def _handler_list(user_handlers, what="handler"):
    """Normalise a handler argument into a list of callables (#34).

    A string satisfies ``hasattr(__iter__)``, so the old code split it into one
    handler per character and failed later with "'str' object is not callable".
    """
    if isinstance(user_handlers, (str, bytes)):
        raise TypeError(
            f"{what} must be a callable or an iterable of callables, "
            f"got {type(user_handlers).__name__}: {user_handlers!r}"
        )
    if callable(user_handlers):
        return [user_handlers]
    if hasattr(user_handlers, "__iter__"):
        items = list(user_handlers)
        for item in items:
            if isinstance(item, (str, bytes)) or not callable(item):
                raise TypeError(
                    f"{what} items must be callable, "
                    f"got {type(item).__name__}: {item!r}"
                )
        return items
    raise TypeError(
        f"{what} must be a callable or an iterable of callables, "
        f"got {type(user_handlers).__name__}: {user_handlers!r}"
    )


def _config_handlers(
    user_handlers, *, default_handler=None, logger=None, log_level=None
):
    if isinstance(user_handlers, list) and logger is None:
        return _handler_list(user_handlers)
    handlers = []
    if logger is not None and user_handlers is None:
        assert log_level is not None
        handlers.append(_LazyLogHandler(default_handler, logger, log_level))
    elif logger is not None:
        assert log_level is not None
        handlers.append(
            functools.partial(default_handler, logger=logger, log_level=log_level)
        )
        handlers += _handler_list(user_handlers)
    elif user_handlers is not None:
        handlers += _handler_list(user_handlers)
    return handlers


def _log_backoff(details, logger, log_level):
    msg = "Backing off %s(...) for %.1fs (%s)"
    exc = details.get("exception")
    if exc is not None:
        exc_fmt = f"{type(exc).__name__}: {exc}"
    else:
        exc_fmt = details.get("value", "unknown")
    log_args = [details["target"].__name__, details["wait"], exc_fmt]
    logger.log(log_level, msg, *log_args)


def _log_giveup(details, logger, log_level):
    msg = "Giving up %s(...) after %d tries (%s)"
    exc = details.get("exception")
    if exc is not None:
        exc_fmt = f"{type(exc).__name__}: {exc}"
    else:
        exc_fmt = details.get("value", "unknown")
    log_args = [details["target"].__name__, details["tries"], exc_fmt]
    logger.log(log_level, msg, *log_args)


def _now():
    return time_module.monotonic_ns() / 1_000_000_000


def _elapsed(start):
    return _now() - start


def _is_custom_wait(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


_hot_loop_data: dict[str, float | int] = {"last_retry": 0.0, "count": 0}
_hot_loop_lock = threading.Lock()


def _check_hot_loop() -> None:
    now = time_module.monotonic_ns() / 1_000_000_000
    with _hot_loop_lock:
        prev = _hot_loop_data["last_retry"]
        if prev > 0 and now - prev < 0.1:
            _hot_loop_data["count"] += 1
        else:
            _hot_loop_data["count"] = 0
        _hot_loop_data["last_retry"] = now
        if _hot_loop_data["count"] >= 5:
            logging.getLogger("backon").warning(
                "Hot loop detected: %d retries in quick succession. "
                "Add jitter or increase backoff.",
                _hot_loop_data["count"],
            )
            _hot_loop_data["count"] = 0
