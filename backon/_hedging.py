from __future__ import annotations

import asyncio
import functools
import inspect
import operator
import threading
import time
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor
from concurrent.futures import wait as futures_wait
from typing import Any, TypeVar, cast

from backon._common import _apply_test_overrides
from backon._jitter import full_jitter
from backon._retry import _retry_async_inner, _retry_sync_inner
from backon._retry._helpers import _make_default_condition, _make_default_stop
from backon._typing import (
    P,
    R,
    _Handler,
    _Jitterer,
    _MaybeCallable,
    _MaybeSequence,
    _Predicate,
    _WaitGenerator,
)
from backon._wait_gen import expo

T = TypeVar("T")


class HedgeError(Exception):
    pass


def _check_max_hedge(max_hedge: Any) -> None:
    """Reject max_hedge values that no executor or task list can honour (#80)."""
    if isinstance(max_hedge, bool) or not isinstance(max_hedge, int):
        raise TypeError(f"max_hedge must be an int, got {type(max_hedge).__name__}")
    if max_hedge < 1:
        raise ValueError(f"max_hedge must be at least 1, got {max_hedge}")


def hedge(
    target: Callable[..., R],
    wait_gen: _WaitGenerator = expo,
    *,
    args: tuple[Any, ...] = (),
    kw: dict[str, Any] | None = None,
    max_hedge: int = 3,
    exception: _MaybeSequence[type[Exception]] | None = None,
    max_tries: _MaybeCallable[int] | None = None,
    max_time: _MaybeCallable[float] | None = None,
    jitter: _Jitterer | None = full_jitter,
    on_hedge: _Handler | Iterable[_Handler] | None = None,
    timeout: float | None = None,
    predicate: _Predicate[Any] = operator.not_,
    **wait_gen_kwargs: Any,
) -> R:
    _kw = kw or {}
    if inspect.iscoroutinefunction(target):
        return cast(
            R,
            _hedge_async(
                target,
                wait_gen,
                args=args,
                kw=_kw,
                max_hedge=max_hedge,
                exception=exception,
                max_tries=max_tries,
                max_time=max_time,
                jitter=jitter,
                on_hedge=on_hedge,
                timeout=timeout,
                predicate=predicate,
                **wait_gen_kwargs,
            ),
        )
    return _hedge_sync(
        target,
        wait_gen,
        args=args,
        kw=_kw,
        max_hedge=max_hedge,
        exception=exception,
        max_tries=max_tries,
        max_time=max_time,
        jitter=jitter,
        on_hedge=on_hedge,
        timeout=timeout,
        predicate=predicate,
        **wait_gen_kwargs,
    )


def _make_hedge_target(target, args, kwargs):
    return lambda: target(*args, **kwargs)


class _HedgeAborted(BaseException):
    """Raised inside a losing hedge so it cannot start another target call."""


class _HedgeStop:
    """Stop a hedge that lost the race, in addition to its own limits.

    Without this a losing hedge keeps retrying after the winner has returned,
    and the caller's process never exits while those threads are alive.
    """

    __slots__ = ("_event", "_inner")

    def __init__(self, event: threading.Event, inner: Any) -> None:
        self._event = event
        self._inner = inner

    def __call__(self, state: Any) -> bool:
        return self._event.is_set() or bool(self._inner(state))


def _hedge_sync(
    target: Callable[..., T],
    wait_gen: _WaitGenerator = expo,
    *,
    args: tuple[Any, ...] = (),
    kw: dict[str, Any] | None = None,
    max_hedge: int = 3,
    exception: _MaybeSequence[type[Exception]] | None = None,
    max_tries: _MaybeCallable[int] | None = None,
    max_time: _MaybeCallable[float] | None = None,
    jitter: _Jitterer | None = full_jitter,
    on_hedge: _Handler | Iterable[_Handler] | None = None,
    timeout: float | None = None,
    predicate: _Predicate[Any] = operator.not_,
    **wait_gen_kwargs: Any,
) -> T:
    _check_max_hedge(max_hedge)
    on_hedge_list: list[Any] = []
    if on_hedge is not None:
        on_hedge_list = list(on_hedge) if hasattr(on_hedge, "__iter__") else [on_hedge]

    condition = _make_default_condition(exception, None, predicate)
    finished = threading.Event()
    _tries, _time = _apply_test_overrides(max_tries, max_time)
    stop = _HedgeStop(finished, _make_default_stop(_tries, _time))

    def hedge_sleep(seconds: float) -> None:
        # wake up as soon as another hedge has returned
        finished.wait(seconds)
        if finished.is_set():
            raise _HedgeAborted

    def guarded_target() -> T:
        if finished.is_set():
            raise _HedgeAborted
        return target(*args, **(kw or {}))

    def run_hedge():
        try:
            return _retry_sync_inner(
                guarded_target,
                wait_gen,
                condition=condition,
                max_tries=max_tries,
                max_time=max_time,
                jitter=jitter,
                on_success=None,
                on_backoff=None,
                on_giveup=None,
                on_attempt=None,
                before_sleep=None,
                sleep=hedge_sleep,
                retry_error_callback=None,
                raise_on_giveup=True,
                wait_gen_kwargs=wait_gen_kwargs,
                args=args,
                kwargs=kw or {},
                stop=stop,
            )
        except _HedgeAborted:
            return None

    first_exc = None
    futures: set = set()
    executor = ThreadPoolExecutor(max_workers=max_hedge)
    try:
        for _i in range(max_hedge):
            fut = executor.submit(run_hedge)
            futures.add(fut)
            for handler in on_hedge_list:
                handler(
                    {"max_hedge": max_hedge, "target": target, "hedge_count": _i + 1}
                )  # type: ignore[typeddict-item, typeddict-unknown-key]

        deadline = None if timeout is None else time.monotonic() + timeout
        pending = set(futures)
        while pending:
            remaining = (
                None if deadline is None else max(0.0, deadline - time.monotonic())
            )
            done, pending = futures_wait(
                pending,
                timeout=remaining,
                return_when=FIRST_COMPLETED,
            )
            if not done:
                break
            for fut in done:
                exc = fut.exception()
                if exc is None:
                    return cast(T, fut.result())
                if first_exc is None:
                    first_exc = exc
    finally:
        finished.set()
        for fut in futures:
            fut.cancel()
        executor.shutdown(wait=False, cancel_futures=True)

    if first_exc is not None:
        raise first_exc
    raise HedgeError("all hedged requests failed")


async def _hedge_async(
    target: Callable[..., T],
    wait_gen: _WaitGenerator = expo,
    *,
    args: tuple[Any, ...] = (),
    kw: dict[str, Any] | None = None,
    max_hedge: int = 3,
    exception: _MaybeSequence[type[Exception]] | None = None,
    max_tries: _MaybeCallable[int] | None = None,
    max_time: _MaybeCallable[float] | None = None,
    jitter: _Jitterer | None = full_jitter,
    on_hedge: _Handler | Iterable[_Handler] | None = None,
    timeout: float | None = None,
    predicate: _Predicate[Any] = operator.not_,
    **wait_gen_kwargs: Any,
) -> T:
    _check_max_hedge(max_hedge)
    on_hedge_list: list[Any] = []
    if on_hedge is not None:
        on_hedge_list = list(on_hedge) if hasattr(on_hedge, "__iter__") else [on_hedge]

    condition = _make_default_condition(exception, None, predicate)
    finished = threading.Event()
    _tries, _time = _apply_test_overrides(max_tries, max_time)
    stop = _HedgeStop(finished, _make_default_stop(_tries, _time))

    if _running_under_trio():
        return cast(
            T,
            await _hedge_async_trio(
                target,
                wait_gen,
                condition=condition,
                stop=stop,
                finished=finished,
                on_hedge_list=on_hedge_list,
                args=args,
                kw=kw or {},
                max_hedge=max_hedge,
                max_tries=max_tries,
                max_time=max_time,
                jitter=jitter,
                timeout=timeout,
                wait_gen_kwargs=wait_gen_kwargs,
            ),
        )

    async def run_hedge():
        return await _retry_async_inner(
            lambda: target(*args, **(kw or {})),
            wait_gen,
            condition=condition,
            max_tries=max_tries,
            max_time=max_time,
            jitter=jitter,
            on_success=None,
            on_backoff=None,
            on_giveup=None,
            on_attempt=None,
            before_sleep=None,
            sleep=None,
            retry_error_callback=None,
            raise_on_giveup=True,
            wait_gen_kwargs=wait_gen_kwargs,
            args=args,
            kwargs=kw or {},
            stop=stop,
        )

    tasks = []
    for _i in range(max_hedge):
        tasks.append(asyncio.create_task(run_hedge()))
        for handler in on_hedge_list:
            handler({"max_hedge": max_hedge, "target": target, "hedge_count": _i + 1})  # type: ignore[typeddict-item, typeddict-unknown-key]

    first_exc = None
    pending = set(tasks)
    deadline = None if timeout is None else time.monotonic() + timeout
    try:
        while pending:
            remaining = (
                None if deadline is None else max(0.0, deadline - time.monotonic())
            )
            done, pending = await asyncio.wait(
                pending,
                timeout=remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                break
            for task in done:
                exc = task.exception()
                if exc is None:
                    return cast(T, task.result())
                if first_exc is None:
                    first_exc = exc
    finally:
        finished.set()
        for task in pending:
            task.cancel()

    if first_exc is not None:
        raise first_exc
    raise HedgeError("all hedged requests failed")


def _running_under_trio() -> bool:
    """True when an async hedge runs under trio instead of asyncio."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        try:
            import trio  # noqa: F401
        except ImportError:
            return False
        return True
    return False


async def _hedge_async_trio(
    target,
    wait_gen,
    *,
    condition,
    stop,
    finished,
    on_hedge_list,
    args,
    kw,
    max_hedge,
    max_tries,
    max_time,
    jitter,
    timeout,
    wait_gen_kwargs,
):
    """Hedge with trio primitives; asyncio.create_task has no trio equivalent."""
    import trio

    first_exc = None
    winner: list = []

    async def run_hedge(nursery, index):
        nonlocal first_exc
        for handler in on_hedge_list:
            handler(
                {
                    "max_hedge": max_hedge,
                    "target": target,
                    "hedge_count": index + 1,
                }
            )  # type: ignore[typeddict-item, typeddict-unknown-key]
        try:
            value = await _retry_async_inner(
                lambda: target(*args, **kw),
                wait_gen,
                condition=condition,
                max_tries=max_tries,
                max_time=max_time,
                jitter=jitter,
                on_success=None,
                on_backoff=None,
                on_giveup=None,
                on_attempt=None,
                before_sleep=None,
                sleep=trio.sleep,
                retry_error_callback=None,
                raise_on_giveup=True,
                wait_gen_kwargs=wait_gen_kwargs,
                args=args,
                kwargs=kw,
                stop=stop,
            )
        except trio.Cancelled:
            raise
        except BaseException as exc:
            if first_exc is None:
                first_exc = exc
            return
        if not winner:
            winner.append(value)
        finished.set()
        nursery.cancel_scope.cancel()

    async def run_all():
        async with trio.open_nursery() as nursery:
            for index in range(max_hedge):
                nursery.start_soon(run_hedge, nursery, index)

    try:
        if timeout is None:
            await run_all()
        else:
            with trio.move_on_after(timeout):
                await run_all()
    finally:
        finished.set()

    if winner:
        return cast(T, winner[0])
    if first_exc is not None:
        raise first_exc
    raise HedgeError("all hedged requests failed")


def on_hedge(
    wait_gen: _WaitGenerator = expo,
    *,
    max_hedge: int = 3,
    exception: _MaybeSequence[type[Exception]] | None = None,
    max_tries: _MaybeCallable[int] | None = None,
    max_time: _MaybeCallable[float] | None = None,
    jitter: _Jitterer | None = full_jitter,
    on_hedge: _Handler | Iterable[_Handler] | None = None,
    timeout: float | None = None,
    **wait_gen_kwargs: Any,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(target: Callable[P, R]) -> Callable[P, R]:
        if inspect.iscoroutinefunction(target):

            @functools.wraps(target)
            async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
                return cast(
                    R,
                    await _hedge_async(
                        _make_hedge_target(target, args, kwargs),
                        wait_gen,
                        max_hedge=max_hedge,
                        exception=exception,
                        max_tries=max_tries,
                        max_time=max_time,
                        jitter=jitter,
                        on_hedge=on_hedge,
                        timeout=timeout,
                        predicate=operator.not_,
                        **wait_gen_kwargs,
                    ),
                )

            return cast(Callable[P, R], wrapper)
        else:

            @functools.wraps(target)
            def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
                return cast(
                    R,
                    _hedge_sync(
                        _make_hedge_target(target, args, kwargs),
                        wait_gen,
                        max_hedge=max_hedge,
                        exception=exception,
                        max_tries=max_tries,
                        max_time=max_time,
                        jitter=jitter,
                        on_hedge=on_hedge,
                        timeout=timeout,
                        predicate=operator.not_,
                        **wait_gen_kwargs,
                    ),
                )

            return cast(Callable[P, R], wrapper)

    return decorate


class HedgingRetrying:
    def __init__(
        self,
        wait_gen: _WaitGenerator = expo,
        *,
        max_hedge: int = 3,
        exception: _MaybeSequence[type[Exception]] | None = None,
        max_tries: _MaybeCallable[int] | None = None,
        max_time: _MaybeCallable[float] | None = None,
        jitter: _Jitterer | None = full_jitter,
        on_hedge: _Handler | Iterable[_Handler] | None = None,
        timeout: float | None = None,
        **wait_gen_kwargs: Any,
    ) -> None:
        _check_max_hedge(max_hedge)
        self._wait_gen = wait_gen
        self._max_hedge = max_hedge
        self._exception = exception
        self._max_tries = max_tries
        self._max_time = max_time
        self._jitter = jitter
        self._on_hedge = on_hedge
        self._timeout = timeout
        self._wait_gen_kwargs = wait_gen_kwargs

    def __enter__(self) -> HedgingRetrying:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        pass

    async def __aenter__(self) -> HedgingRetrying:
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        pass

    def call(self, target: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        if inspect.iscoroutinefunction(target):
            raise TypeError("Use async_call for async functions")

        def wrapped() -> T:
            return target(*args, **kwargs)

        return _hedge_sync(
            wrapped,
            self._wait_gen,
            max_hedge=self._max_hedge,
            exception=self._exception,
            max_tries=self._max_tries,
            max_time=self._max_time,
            jitter=self._jitter,
            on_hedge=self._on_hedge,
            timeout=self._timeout,
            predicate=operator.not_,
            **self._wait_gen_kwargs,
        )

    async def async_call(
        self, target: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any
    ) -> T:
        async def wrapped():
            return await target(*args, **kwargs)

        return await _hedge_async(
            wrapped,  # type: ignore[arg-type]
            self._wait_gen,
            max_hedge=self._max_hedge,
            exception=self._exception,
            max_tries=self._max_tries,
            max_time=self._max_time,
            jitter=self._jitter,
            on_hedge=self._on_hedge,
            timeout=self._timeout,
            predicate=operator.not_,
            **self._wait_gen_kwargs,
        )
