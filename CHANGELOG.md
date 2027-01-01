## Behaviour changes since 4.4.5

These are deliberate changes in what the library does, not just bug fixes. Each
one either makes a documented promise true or replaces a silent failure with a
visible one.

- **`on_hedge` runs once per hedge request**, with the running `hedge_count`; it used to run once with `hedge_count == max_hedge`. The handler was documented as per-request, and firing once made it useless for observing hedges.
- **The fast path resolves the upcoming wait before `stop()` runs.** Without it `stop_before_delay` silently behaved like `stop_after_delay`; the cost is one extra wait-generator step on the attempt that stops the loop.
- **A non-callable handler (a string, a number) raises `TypeError` at setup.** A string used to be split into one handler per character and fail later with `'str' object is not callable`, far from the cause.
- **An async handler passed to a synchronous retry raises `TypeError`.** It used to be dropped with only a `RuntimeWarning`, so the handler silently never ran.
- **An async `giveup` raises `TypeError`.** It was never awaited and looped forever.
- **Uncapped `expo`, `fibo` and `wait_random_exponential` saturate at the largest representable wait** instead of raising `OverflowError` around the 1024th retry. An unbounded backoff should not crash the retry loop; a `max_value` still stops it at the cap.
- **An exception outside the `exception=` list always propagates**, even with `raise_on_giveup=False`; it used to be swallowed into `None` and reported to `retry_error_callback`. A non-retryable error is not a giveup.
- **Running out of retries on `TryAgain` raises `RetryError`** (it returned `None`) and reports a giveup to `on_giveup`/`retry_error_callback`, like every other giveup.
- **A number returned by predicate is no longer a custom wait.** The result is coerced to bool: a non-zero number retries using the wait generator, and 0 means do not retry. A predicate returning `0` used to be read as a zero wait, which retried forever without pausing.
- **`wait_combine` and `+` give each generator only the kwargs it accepts**, and a kwarg nobody accepts raises `TypeError`. `wait_combine(expo, constant)` with `base=` and `interval=` used to fail on whichever generator was checked first.
- **`state.idle_for` counts time spent waiting**, not the cumulative elapsed time, which made the statistic grow quadratically.
- **An invalid `max_hedge` raises `ValueError`/`TypeError` up front**, instead of a `ThreadPoolExecutor` error or a bare `HedgeError` after creating nothing.
- **Async hedging works under trio**; `@on_hedge` on an async function used to raise `RuntimeError: no running event loop`.
- **`RateLimiter` waits until it grants a slot** instead of sleeping the remaining time and running the refused call anyway, which let a window carry one call more than allowed.
- **`details["target"]` is the decorated function**, not an internal wrapper, so `details["target"].__name__` is meaningful again.
- **Reusing one decorator no longer duplicates log records**; each decoration was adding its handlers to the shared closure.
- **`wait_exponential_jitter` starts at `initial`**, not twice that; the first wait was doubled, which made every jittered backoff start at the wrong place.
- **Hedging returns the first success** instead of waiting for the slowest call; a hedge exists to take the fastest answer, not the slowest one.
- **Iterating a `Retrying` raises the failure** when the wait values run out, instead of ending silently; a `for` loop that just stops looks like success to the caller.
- **Coverage is measured on every module** (`fail_under` 97): the old 100% excluded `_hedging.py`, `_testing.py` and `_trio.py`.
- **Generator targets are still buffered** (known issue, #62): the generator runs to completion before the first item reaches the caller. Streaming would duplicate items on any retry after the first delivery, because a retry cannot know what the consumer already kept.
## 4.5.3 - 2027-01-01

Bugs found by exercising the public API on 4.5.2.

### Fixed

- `hedge()` without `max_tries` left the losing hedges retrying after the winner returned, so the process never exited. A losing hedge now stops at its next decision point and its sleep is interrupted, in the sync and the async API.
- A `BaseException` (`KeyboardInterrupt`, `SystemExit`) during a `HALF_OPEN` trial did not give the trial slot back, leaving the breaker shut for every later caller. It is released now, in `CircuitBreaker` and in `BreakerRetrying`, sync and async.
- Running out of retries on `TryAgain` raised `RetryError` without calling `on_giveup` or `retry_error_callback`. Exhausting `TryAgain` is a giveup, so it now reports one, sync and async.
- Async hedging only worked under asyncio: `@on_hedge` on an async function raised `RuntimeError: no running event loop` under trio. The async hedge now uses a trio nursery and cancel scope when no asyncio loop is running.
- `expo`, `wait_random_exponential` and `fibo` raised `OverflowError` once the wait left the float range (an uncapped exponential after ~1024 retries, a float base earlier). A wait that leaves the range, or a product that comes out non-finite, saturates at the largest representable wait now, and still stops at `max_value` when it is set.
- An async handler passed to a synchronous retry (`before`, `on_backoff`, ...) was silently dropped with a `RuntimeWarning`. It raises a clear `TypeError` now.
- Iterating a `Retrying` whose wait generator runs out (a finite `interval=[...]` list) ended the loop silently and swallowed the failure; it raises the failure now, like any other giveup.
- Reusing one decorator on several functions duplicated every log record: each decoration added its handlers to the shared closure. Handlers are built per decoration now.
- `details["target"]` was the internal wrapper instead of the decorated function, so `details["target"].__name__` reported a lambda.
- `RateLimiter` waited out a refused attempt and then ran it anyway, so a window could carry one call more than allowed. It waits until the limiter grants the slot.
- On Python 3.11+ (`concurrent.futures.TimeoutError` is an alias of the builtin there), a target raising its own `TimeoutError` was reported as `AttemptTimeoutError`. The loop tells the two apart by whether the future finished.

### Documentation

- `attempt_timeout` and the async handler rules are spelled out in the README.
- Known issue: generator targets are buffered, and why that is the deliberate choice (#62).

## 4.5.2 - 2027-01-01

Mostly coverage work, plus the two trio fixes listed below. No new API, but the
two fixes do change what happens in the cases they cover.

### Coverage

- The files that used to be excluded from measurement are covered by real tests now: `_hedging.py`, `_testing.py` and `_trio.py` are measured and exercised instead of omitted. Total coverage goes from 92% to 99% (825 tests), and `fail_under` moves to 97 so the level is locked in.
- `backon/_trio.py` had no test that ran a real trio loop: the trio retry loop is now driven under `trio.run` for predicates, exceptions, giveups, custom waits, `attempt_timeout`, handler wrapping, the disabled path and the "trio is not installed" refusal.
- The deprecated `backon._sync` / `backon._async` shims and the hedging error paths (all hedges failing, hedge timeout, the `on_hedge` decorator, the `HedgingRetrying` context managers) are covered.

### Fixed

- trio: a custom wait returned by `giveup` ignored `max_tries`/`max_time` and retried forever.
- trio: when the wait generator was exhausted on the `attempt_timeout` path, re-raising the `StopIteration` inside the coroutine surfaced as `RuntimeError: coroutine raised StopIteration` instead of the timeout error.

## 4.5.1 - 2027-01-01

Fixes for the remaining open bug reports. Each one has a regression test in
`tests/test_regressions_451.py` that fails on 4.5.0.

### Fixed

- `max_hedge` was not validated: `0` and negative values died inside the executor (`ValueError: max_workers must be greater than 0`) in the sync API and ended in `HedgeError` in the async one. It is rejected up front now, and a non-int raises `TypeError` (#80).
- `on_hedge` fired once, with `hedge_count` always equal to `max_hedge`, instead of once per hedge request with the running count (#51).
- `retry_all` discarded the custom wait returned by a sub-condition, so combining a condition that returns a float silently lost the wait; `retry_any` already kept it (#41).
- A handler passed as a string was split into one handler per character and failed later with `'str' object is not callable`; a non-callable handler raises a clear `TypeError` (#34).
- `RetryingCaller`/`AsyncRetryingCaller` turned an empty `wait_gen_kwargs` dict into `None`, which only worked because the retry loop converted it back (#29).
- `state.idle_for` accumulated the total elapsed time on every failure, so it grew quadratically; it counts the time actually spent waiting now (#33).
- `wait_combine` and `+` forwarded every shared kwarg to every sub-generator, so `wait_combine(expo, constant)` with `base=` and `interval=` raised `TypeError`. Each generator receives the kwargs it accepts, and a kwarg no generator accepts is reported (#52).
- The fast path's `_FastState`/`_FastOutcome` lacked `start_time`, `idle_for`, `target` and `outcome.wait`, so `stop_before_delay` silently behaved like `stop_after_delay` and custom conditions reading those fields raised `AttributeError`. The fields are exposed, and the upcoming wait is resolved before `stop()` runs (#35, #45).
- A wait-generator kwarg the generator does not accept reported the private class name; the error now names the parameter, the accepted parameters, and points out that `condition`/`stop`/`name` belong to the retry call (#53).

### Documentation

- `wait_chain` is documented as cycling through its generators, one value each in turn, instead of "sequentially" (#55).
- `attempt_timeout` documents that a synchronous call already running in its worker thread cannot be interrupted when the timeout expires; the thread finishes in the background (#82).

## 4.5.0 - 2027-01-01

Every item below was reproduced against 4.4.5 first and has a regression test in
`tests/test_regressions_450.py` that fails on 4.4.5.

### Fixed

- An exception outside the `exception=` list was swallowed into `None` when `raise_on_giveup=False`, and `retry_error_callback` ran for it. Non-retryable exceptions now always propagate, in the slow and the fast path.
- `TryAgain` running out of retries returned `None`; it now raises `RetryError` (or returns `None` when `raise_on_giveup=False`, like any other giveup).
- `max_time` was measured when an attempt started, so a slow attempt still got a second try. The elapsed time is now recorded when the attempt ends.
- `giveup` returning a truthy non-bool (a `re.Match`, a string) kept retrying; the result is coerced to `bool`. An async `giveup` was never awaited and looped forever; it now raises `TypeError`.
- A predicate returning `0` was treated as a custom zero wait instead of "do not retry"; predicate results are booleans now.
- `max_time` rejected `timedelta` with a `TypeError`; it is converted to seconds.
- Sync and async hedging waited for the slowest call and discarded successful hedges when the first finisher failed. The first success now wins, and a failure only ends the call once every hedge has failed.
- `BreakerRetrying` with `raise_on_giveup=False` recorded a failure as a success; it now records the failure.
- `CircuitBreaker` counted cancellation and `KeyboardInterrupt` as failures.
- `CircuitBreaker` could deadlock: a slow call finishing successfully after the breaker opened reset the failure counter, and a failed `HALF_OPEN` trial then left it stuck. Successes recorded while `OPEN` are ignored, and a failed trial reopens the breaker with a fresh recovery window.
- `test_config(max_backoff=...)` did nothing; the cap is applied to every wait.
- `assert_retried`/`assert_not_retried` swallowed the call's exception before checking the count, so a failing call passed the assertion.
- `Retrying.call()`/`async_call()` retried with `enabled=False`; the flag is honoured there too.
- A callable `max_tries`/`max_time` was evaluated when the decorator was built; it is resolved on every call.
- `wait_random_exponential` and `wait_exponential_jitter` raised `OverflowError` after about 1024 attempts even with a cap.
- `wait_exponential_jitter` returned twice `initial` as its first wait.
- An async `before` handler was never awaited.
- `retry_with(wait_gen=...)` passed the previous generator's kwargs to the new one and raised `TypeError`.
- Async retries needed an asyncio loop even under trio; `trio.sleep` is used when no asyncio loop is running.

### Coverage

- `fail_under` moves to 90: with every module measured (no `omit` list) the suite reports 92% on 3.10 and 91% on 3.12, so the gate sits below the lowest version instead of failing the matrix on cross-version differences. Codecov still reports the real number.

### Documentation

- The README claimed `+` chains wait generators sequentially; it sums them, like `wait_combine`.
## 4.4.6 - 2027-01-01

Tooling and documentation only; no library code changed.

- The Security Audit workflow exported nothing: `pip-audit` ran with no target and audited the runner's own environment. It now audits the exported lock, and the first real run flagged PYSEC-2026-1845 in pytest 8.4.2 (ignored by ID because the fix needs Python >= 3.10 and the project still supports 3.9).
- The Codecov uploader was downloaded with `curl` and executed without an integrity check; it is now `codecov/codecov-action` pinned by full SHA.
- The Coverage workflow ran on every branch push and every pull request, uploading the same commit twice; both triggers are limited to main.
- The stale bot exempted `bug`, `enhancement` and `help wanted`, which are the labels on every open issue; it can act on the backlog now.
- The release build now fails when the release tag and `pyproject.toml` version disagree, which is what broke the v4.4.3 publish.
- The website is updated to the current release and no longer documents the metrics API removed in 4.3.0.

## 4.4.5 - 2026-08-03

- Fix `ThreadPoolExecutor` leak on the exception path when `attempt_timeout` is set (#36). The executor created per attempt was only shut down on the timeout path, leaking worker threads whenever the target raised an exception. `_retry_loop_sync` now wraps the executor in `try/finally` so `_executor.shutdown(wait=False)` runs on every code path (success, timeout, and exception).
- Fix handler `details` dict always containing empty `args` and `kwargs` (#73). The real call arguments were never threaded into `RetryState`/`RetryCallState`, so handlers reading `details["args"]`/`details["kwargs"]` (e.g. `details["kwargs"]["query_id"]`) got `()`/`{}` and raised `KeyError`. `args`/`kwargs` are now plumbed from every entry point (`on_exception`/`on_predicate` sync+async, sync/async generators, `Retrying.call`/`async_call`, `RetryingCaller`/`AsyncRetryingCaller`, `hedge`) into the retry loop, and `RetryState`/`RetryCallState` are constructed with them so every handler (`on_attempt`, `on_backoff`, `on_giveup`, `on_success`, `before`, `after`, `before_sleep`) receives the actual call arguments.
- Add regression tests for both issues: executor thread leak (decorator, functional API, `RetryingCaller`, success path) and handler `details` args/kwargs (sync+async, generators, `Retrying`/`RetryingCaller`/`AsyncRetryingCaller`, `on_backoff`/`on_giveup`/`on_success`/`on_attempt`/`before`/`after`/`before_sleep`), including the `KeyError` reproduction from the issue.

## 4.4.4 - 2026-07-25

- Fix `hedge()` functional API not accepting arguments for the target function (#43). Added `args` and `kw` keyword-only parameters to `hedge()`, `_hedge_sync()`, and `_hedge_async()`, forwarding them to the target via `_make_hedge_target`.
- Fix fast path silently discarding float return values from `condition`/`giveup` (#38). Added `_is_custom_wait` detection in `_retry_fast_sync` and `_retry_fast_async`, so custom wait times are used instead of calling `_next_wait()`.
- Add tests for both bugs.

## 4.4.3 - 2026-07-24

- Remove dead code: 5 unreachable `if state.outcome is not None` guards in `_decide.py`, 2 `return True` dead-code statements in `_decorator.py` and `_helpers.py`, 1 always-true `if user_handlers is not None` guard in `_common.py`.
- Add `# pragma: no cover` to the `ParamSpec` stub in `_typing.py` (unreachable on Python 3.13+).
- Achieve 100% branch coverage across all 20 source files by adding real tests for uncovered branches in `_decide.py`, `_loops.py`, `_inner.py`, `_classes.py`, `_common.py`, `_decorator.py`, `_fast.py`, `_helpers.py`, `_state.py`, `_conditions.py`, `_wait_gen.py`, and `_typing.py`.
- Remove duplicated tests from `test_coverage_gaps.py` (overlap with `test_edge_cases.py`).

## 4.4.2 - 2026-07-22

- Documentation: remove stale Metrics references from README. The metrics instrumentation (`MetricsCollector`, `PrometheusMetrics`, `OTelMetrics`, `StructlogMetrics`, `get_metrics_collector`, `set_metrics_collector`) was removed as dead code in 4.3.0, but the README still listed a `[Metrics](#metrics)` ToC entry (broken link), advertised "Prometheus / OpenTelemetry / structlog metrics" in the Features list, and included a "Metrics | Prometheus / OTel" row in the migration table. All three references are now gone.
- Documentation: fix `AGENTS.md` Release Process step 1, which instructed to bump `__version__` in `backon/__init__.py`. That value is read dynamically from `importlib.metadata`; only `version` in `pyproject.toml` needs bumping. Now consistent with the Versioning section.

Note: mypy `python_version` stays at `3.10` even though 4.4.0 restored Python 3.9 runtime support. mypy 2.x dropped `python_version = "3.9"` (minimum supported target is 3.10); 3.9 compatibility is enforced via `Union`/`Optional` in module-level aliases, `from __future__ import annotations` in `_decorator.py`, and the Python 3.9 entry in the CI matrix.

## 4.4.1 - 2026-07-21

- Fix `raise_on_giveup=False` silently swallowing `KeyboardInterrupt`, `SystemExit`, and `GeneratorExit` (#31). All retry loops (fast and slow, sync and async) now use `except Exception` instead of `except BaseException`, letting control-flow exceptions propagate naturally.
- Fix `BreakerRetrying.call()` and `BreakerRetrying.async_call()` ignoring `half_open_max_calls` when the circuit breaker is in `HALF_OPEN` state (#26). Added the same HALF_OPEN guard that `CircuitBreaker.call()` uses, preventing unlimited concurrent calls during recovery.
- Add tests for KeyboardInterrupt/SystemExit/GeneratorExit propagation through retry loops.
- Add tests for BreakerRetrying HALF_OPEN state enforcement.

## 4.4.0 - 2026-07-21

- **Python 3.9 support restored**. Minimum Python is now 3.9 (was 3.10).
- Replace `X | Y` in module-level type aliases with `Union[X, Y]` / `Optional[X]`.
- Add `from __future__ import annotations` to `_decorator.py` so `X | Y` in function signatures is not evaluated at runtime.
- Add conditional `ParamSpec` import with a runtime stub for Python 3.9.
- Update CI matrix to include Python 3.9.
- Update ruff `target-version = "py39"`.

## 4.3.0 - 2026-07-18

- **Breaking**: Remove dead metrics instrumentation (`MetricsCollector`, `PrometheusMetrics`, `OTelMetrics`, `StructlogMetrics`, `get_metrics_collector`, `set_metrics_collector`). Never called by retry loops — entirely dead code.
- **Breaking**: Remove dead ReadTheDocs config and `docs/` directory. RTD was unused and referencing a non-existent `docs/conf.py`.
- Fix trio `AttemptTimeoutError` never caught — unified `except trio.TooSlowError` / `except AttemptTimeoutError` into single handler.
- Fix mutable wait generator singletons (`expo`, `constant`, `fibo`, `decay`, etc.) sharing internal state across uses. Wrapped in `_WaitFactory`.
- Refactor `_decorator.py` from 843 to 563 lines (‑33%). Extracted `_prepare_handlers()`, `_build_retry_kw()`, `_make_retry_with()`.
- Enable C4 (comprehensions) and RUF (ruff-specific) lint rules.
- Rewrite `CONTRIBUTING.md` to reference `AGENTS.md` as single source of truth for technical rules.
- Add `ruff format --check` to the pre-commit checklist in `AGENTS.md`.

## 4.2.5 - 2026-07-17

- Fix `_RetryAttempt.__exit__` swallowing `KeyboardInterrupt`, `SystemExit`, and `GeneratorExit` (#39). `__exit__` now only suppresses `Exception` subclasses, letting `BaseException` subclasses propagate naturally. (codevoyager-ai-dev)

## 4.2.4 - 2026-07-15

- Fix `_maybe_call` swallowing legitimate `TypeError` exceptions from called functions (#48). Previously all `TypeError` exceptions were caught and silenced; now only argument-mismatch errors cause the fallback to return the callable, while real bugs propagate. (fazalpsinfo-cmyk)
- Fix `_Wait.__call__` not accepting positional arguments (#49). Calling e.g. `constant(0.05)` or `expo(10)` no longer raises `TypeError`. Pre-configured kwargs (e.g. `expo(max_value=10)`) are preserved when chained with positional args. (fazalpsinfo-cmyk)

## 4.2.3 - 2026-07-10

- Documentation: rewrite the `AGENTS.md` `Architecture` section to match the actual repository layout (#24). The previous text pointed AI agents and contributors to `backon/_sync.py`, `backon/_async.py`, and a non-existent `backon/_retry.py` for retry logic; those are now deprecation stubs / non-existent files. The new section documents the `_retry/` subpackage (`_api.py`, `_classes.py`, `_decide.py`, `_fast.py`, `_helpers.py`, `_inner.py`, `_loops.py`) alongside `_circuit_breaker.py`, `_conditions.py`, `_context.py`, `_hedging.py`, `_instrumentation.py`, `_rate_limiter.py`, `_state.py`, `_testing.py`, `_trio.py`, and the `py.typed` PEP 561 marker, and explicitly calls out `_sync.py` / `_async.py` as `DeprecationWarning` stubs. Notes that `tests/` uses feature-oriented naming rather than a one-`test_`-per-source mirror.

## 4.2.2 - 2026-07-10

- Fix `stop_before_delay(max_delay)` actually stopping the retry loop (#23). `_decide_outcome` now writes the upcoming wait into `state.outcome.wait` before invoking the `Stop` predicate, so `elapsed + wait >= max_delay` evaluates against the real upcoming wait rather than `0`. Verified with a wait-incrementing loop where `stop_before_delay(0.3)` stops at the 3rd attempt (sum of sleeps < 0.31s). The README description is updated to: "Stop if the upcoming wait would make `elapsed + wait >= max_delay`".
- Documentation (#23): the README "Context manager" section now clarifies that `Retrying.__exit__`/`__aexit__` (and the `BreakerRetrying`/`HedgingRetrying` twins) are a scoping device and do not re-raise the final exception — use `r.statistics` after the call. The Rate Limiter section now clarifies that `RateLimitError` is raised only by direct `RateLimiter` usage; inside a retry loop exceeding the limit just throttles by sleeping. The migration section adds a note that `backon.__version__` is read from `importlib.metadata` (a `pip install backon` is required; running from a source checkout without installing returns `"0.0.0"`).
- The contextvars claim ("thread-safe and async-safe") is now backed by every retry configuration (the fast-path fix landed in #19 / 4.1.4 already covers it), and the operator-composition example is now backed by code (the kwarg-preservation fix landed in #15 / 4.1.5).
- Add `test_stop_before_delay_actually_stops_retry_loop` and `test_stop_before_delay_predicate_based_actually_stops` (`tests/test_edge_cases.py`) covering the exception-based and predicate-based retry paths.

## 4.2.1 - 2026-07-10

- Documentation: replace private-module imports in README examples with the public API (#21). The Circuit Breaker, Hedging, Metrics, Testing Utilities, and auto-detection snippets now use `from backon import ...` for symbols already in `__all__`. The `_auto_detect_collector` private helper was replaced with `backon.get_metrics_collector()`. The Trio section and migration table now explicitly document `backon._trio` as the deliberately private, optional-dependency surface (trio helpers are intentionally not re-exported).

## 4.2.0 - 2026-07-10

- `RetryingCaller` and `AsyncRetryingCaller` now accept and forward the full set of retry options (#20). Previously they silently dropped `giveup`, `predicate`, `condition`, `stop`, the `on_*` handlers, `retry_error_callback`, `raise_on_giveup`, `logger`, `before`/`after`, and `name`. The Dynamic Backoff feature (giveup predicate / float return) and the Handlers API are now reachable through the callable caller surface, consistent with `Retrying`, `retry()`, and the decorators.
- Add `TestCallerForwardsFullOptions` (12 tests) to `tests/test_retrying_caller.py` covering giveup, predicate-based retry, on_attempt / on_giveup handlers, condition / stop composition objects, retry_error_callback, raise_on_giveup, copy preservation, and the async twins.

## 4.1.5 - 2026-07-10

- Fix `assert_retried()` / `assert_not_retried()` ignoring their `fn` argument (#22). Both helpers now wrap the user-supplied `fn` in a counting spy, drive it through `on_exception`, and assert the spy was invoked exactly `expected_tries` (resp. exactly 1) times. `assert_retried` failing when `fn` does not actually raise is now detectable instead of silently passing.
- Add `tests/test_assertions.py` (7 tests) covering fn invocation, the non-raising-fn failure path, non-`ValueError` exceptions, and the raising-fn path of `assert_not_retried`.
- Fix wait generators losing pre-configured kwargs when composed with `+`, `wait_combine()`, or `wait_chain()` (#15). `_Wait` now stores its original constructor args/kwargs and `__call__` merges them with any caller-supplied kwargs, so pre-configured instances such as `backon.expo(base=3)` and `backon.constant(interval=0.2)` preserve their configuration through composition and re-instantiation inside the retry loop.
- Add `TestPreconfiguredKwargsPreserved` (7 tests) to `tests/test_wait_combine.py` covering `wait_combine`, the `+` operator, `wait_chain`, decorator integration, and call-time kwarg override.

## 4.1.4 - 2026-07-10

- Fix `is_retrying()` / `get_attempt_number()` returning `None` inside a retry when the fast path was active (#19). The fast paths `_retry_fast_sync` and `_retry_fast_async` now enter `_retry_context_manager(state.tries)` around the `target()` call, matching the non-fast path. The README's "contextvars — thread-safe and async-safe" guarantee now holds for every retry configuration, not only those that force the slow path.
- Add `TestFastPathRetryContext` (5 tests) to `tests/test_fast_path.py` covering sync, async, functional API, and the outside-retry default.

## 4.1.3 - 2026-07-10

- Fix `raise_on_giveup=False` being silently ignored in the fast path (#17): `_retry_fast_sync` and `_retry_fast_async` now thread the `raise_on_giveup` flag and return `None` on giveup when it is `False`, matching the non-fast path (`_retry_loop_*`).
- Fix the fast path raising `RuntimeError("stop triggered on success")` when the `stop` predicate fires on the same iteration where the target call succeeds but the condition still asks for a retry (#18): the fast path now returns the successful `ret` in that case, matching `_decide_outcome`/`_retry_loop_*` behaviour.
- Add `tests/test_fast_path.py` covering both regressions (sync + async, direct `_retry_fast_*` calls and via decorators).

## 4.1.2 - 2026-07-10

- Fix `hedge()` raising `TypeError: 'NoneType' object is not callable` whenever the target function raised (issue #16). The hedge helpers now build a default `RetryCondition` via `_make_default_condition(exception, giveup, predicate)` before fanning out, mirroring `_retry_sync`/`_retry_async`. Hedge futures also honour the final exception by passing `raise_on_giveup=True` so that a fully-failed hedge surfaces the real error instead of `None`.
- Add `tests/test_hedging.py` with sync/async/decorator/context-manager coverage for `hedge()`, `on_hedge()`, and `HedgingRetrying` (18 tests, 1 skipped pending #18).

## 4.1.1 - 2026-07-09

- Fix mypy type errors and ruff formatting issues in 4.1.0 release.

## 4.1.0 - 2026-07-09

- Add fast path (`_fast.py`) — monolithic inline retry loop for the common case (no handlers, no state tracking). Avoids `RetryState`/`Attempt` dataclass allocations, `_decide_outcome()`, `_call_hdlrs`, `_retry_context_manager`, and `to_details()` dict creation. ~3μs per success call (was ~22μs).
- Replace generator-based wait generators with class-based `_Wait` subclasses — removes `.send()`/`yield` overhead, uses direct `.next(send_value)` method. ~15% faster wait gen iteration.
- Add `_is_fast_path()` gate — decorator, functional, and callable APIs auto-detect when fast path is safe and dispatch to the monolithic loop.
- Remove dead generator functions `_wait_random_exponential` and `_wait_chain` (replaced by class-based `_WaitRandomExponential` and `_WaitChain`).
- Performance (benchmarked against tenacity): 1.2x faster on success path (42µs vs 51µs), 3.6x faster on 3-retry path (107µs vs 387µs).

## 4.0.0 - 2026-07-07

- Remove dead code (`_sync.py`, `_async.py`) — 507 lines of duplicate logic no longer imported anywhere; replaced with `DeprecationWarning` stubs
- Make `_config_handlers` lazy — default log handlers are no longer created eagerly at decoration time; uses `_LazyLogHandler` to defer `functools.partial` creation until first backoff/giveup event
- Replace `time.monotonic()` with `time.monotonic_ns()` in `_now()` and `_check_hot_loop()` for lower overhead time retrieval
- Remove `_sync.py` and `_async.py` from coverage omit — they now count toward coverage

## 3.8.0 - 2026-07-06

- Add `wait_combine()` — sum multiple wait strategies at each step (unlike `+` which chains sequentially)
- Add `retry_with()` on decorated functions — create modified copies at the call site (e.g. `fn.retry_with(max_tries=2)`)
- Add generator retry support — sync generators and async generators are now automatically retried, restarting from scratch on each attempt
- Add `StructlogMetrics` — structured logging via structlog, auto-detected when `structlog` is installed
- Add auto-detection of instrumentation — `prometheus_client` and `structlog` are detected automatically, no manual `set_metrics_collector()` needed for basic setups

## 3.7.3 - 2026-07-05

- Fix ruff formatting in `_decide.py`, `_loops.py`, `_testing.py`

## 3.7.2 - 2026-07-05

- Fix `_check_hot_loop` thread-safety — properly guarded with `threading.Lock`
- Fix line length violation in `_common.py` (89 → 88)

## 3.7.1 - 2026-07-05

- Fix `assert_retried()` — now properly drives retries through `_retry_sync_inner` instead of direct call
- Fix `test_config()` / `limit_retries()` / `remove_backoff()` — no longer no-ops; now modify `_common._TEST_CONFIG` which is read by all retry loops
- Fix `retry_unless_exception_type` — now inherits from `retry_if_not_exception_type`, removing duplicate code
- Remove coverage `omit` — all modules now count toward the 95% coverage threshold (actual: 98.23%)
- Fix Iterator API `Retrying.__iter__` — uses meaningful target name instead of `lambda: None`
- Fix `_hot_loop_data` thread-safety — guarded by `threading.Lock`
- Refactor `_retry_loop_sync`/`_async` — extract shared decision logic into `_decide_outcome`, reducing ~460 lines of duplicate logic to ~140
- Split `_retry.py` (1277 lines) into 7 focused submodules under `_retry/` package
- Cover 98.23% of codebase (+39 new tests across edge cases, thread-safety, circuit breaker, wait generators)

## 3.7.0 - 2026-07-01

- Add `RateLimiter` + `RateLimitError` — sliding window rate limiter integrated into all retry loops
- Add `attempt_timeout` parameter — per-attempt timeout via `ThreadPoolExecutor` (sync) or `asyncio.wait_for` (async)
- Export all hidden modules to public API: `CircuitBreaker`, `BreakerRetrying`, `hedge`, `on_hedge`, `HedgingRetrying`, `PrometheusMetrics`, `OTelMetrics`, `disable_retries`, `test_config`, `assert_retried`, `wait_random`, `wait_exponential_jitter`, `wait_none`, `Details`, `retry_if_not_exception_type`, `retry_unless_exception_type`, `retry_if_not_exception_message`, `retry_if_exception_cause_type`
- Fix `RetryingCaller` to raise `TypeError` for async targets (use `AsyncRetryingCaller` instead)
- Fix `AsyncRetryingCaller` to properly use `async def wrapped()` wrapper
- Fix `ThreadPoolExecutor` shutdown in attempt_timeout to use `wait=False` / cancel futures
- Wrap `wait_random`, `wait_exponential_jitter`, `wait_none` as `_Wait` objects for `+` composition
- Add docstrings to `TryAgain`, `RetryError`, `AttemptTimeoutError`, `sleep_using_event`
- Rewrite README.md in Standard README format covering all v3.7.0 features

## 3.6.1 - 2026-06-30

- Fix CI: coverage 88% → 91%, ruff formatting
- Refactor `_retry_loop_sync`/`_async` to use `_next_wait` (reduce duplication)
- Add tests for edge cases (default jitter, custom condition float, sequence exceptions, Retrying iterator)

## 3.6.0 - 2026-06-30

- Add `is_retrying()` / `get_attempt_number()` — `contextvars`-based retry context inspection
- Add dynamic backoff via `giveup` return value — return `float` to override wait per attempt (respect Retry-After headers)
- Add hot loop detection — warns when 5+ retries occur with < 100ms between them
- Add `RetryingCaller` / `AsyncRetryingCaller` — callable objects with pre-bound exception type via `.on()`
- Export new public API: `is_retrying`, `get_attempt_number`, `RetryingCaller`, `AsyncRetryingCaller`

## 3.5.0 - 2026-06-30

- Add `CircuitBreaker` + `BreakerRetrying` — circuit breaker pattern with CLOSED/OPEN/HALF_OPEN states
- Add `hedge()` / `on_hedge()` / `HedgingRetrying` — concurrent hedging requests (first-success-wins)
- Add `MetricsCollector`, `PrometheusMetrics`, `OTelMetrics` — optional Prometheus/OpenTelemetry instrumentation
- Add `testing` module — `disable_retries()`, `limit_retries()`, `remove_backoff()`, assertion helpers
- Add `_trio` module — retry support for trio async framework
- Modernize packaging: PEP 639 SPDX license, `license-files`
- CI: add concurrency cancel-in-progress, pip cache
- Release: separate build/publish jobs with PEP 740 attestations

## 3.4.0 - 2026-06-28

- Add `RetryCallState` dataclass with `elapsed`, `statistics`, `seconds_since_start`, `to_details()` for per-call introspection
- Add `before`/`after` hooks in `retry()`, `Retrying()`, `on_predicate()`, `on_exception()`
- Add `Retrying.call_state` property returning current `RetryCallState`
- Add `Retrying.statistics` property returning call state statistics (attempt_number, elapsed, idle_for, start_time)
- Wire `RetryCallState` through `_retry_loop_sync`/`_retry_loop_async` for future instrumentation
- Export `RetryCallState` from `backon` public API

## 3.3.0 - 2026-06-28

- ~~Optimize performance: 7.6x faster than tenacity and backoff in retry benchmarks~~
- Replace expensive `traceback.format_exception_only()` with direct `str(exc)` formatting in log handlers
- Remove double handler configuration in decorator path (was calling handlers twice)
- Skip `time.sleep(0)` when wait time is zero
- Inline hot functions (`_elapsed`, `_now`, `_next_wait`) in retry loops
- Add `_retry_sync_inner`/`_retry_async_inner` fast path for pre-configured handlers
- Add `_config_handlers` fast path to skip `hasattr` for pre-configured lists
- Remove unused imports (`sys`, `traceback`, `_next_wait`)

## 3.2.0 - 2026-06-28

- Add `|` / `&` operator overloading for `Stop` and `RetryCondition` composition
- Add `+` operator for wait generator composition (e.g. `expo + constant`)
- Add iterator API: `for attempt in Retrying(...): with attempt: fn()`
- Add `Retrying.copy()` method for creating modified copies
- Add `name` parameter to `retry()` and `Retrying()` for identification
- Add `retry_if_not_exception_type`, `retry_unless_exception_type` conditions
- Add `retry_if_not_exception_message(match, regex)` condition
- Add `retry_if_exception_cause_type(exc_types)` condition (walks `__cause__` chain)
- Add `wait_random(min, max)` — uniform random wait generator
- Add `wait_exponential_jitter(initial, max, jitter)` — exponential backoff with jitter
- Add `wait_none()` — no-wait sentinel generator
- Add `_to_seconds()` helper with `timedelta` support for `max_time`
- Add `AttemptResult` dataclass for iterator API results
- Use `ParamSpec` for proper decorator type signature preservation
- Update AGENTS.md to reflect new versioning rules

## 3.1.0 - 2026-06-28

- Add functional API `retry()` — call `backon.retry(fn, backon.constant, max_tries=5, ...)`
- Add `Retrying` context manager — `with backon.Retrying(...) as r: r.call(fn)`
- Add `Retrying.async_call()` for async context managers
- Add `TryAgain` exception for manual retry signaling
- Add `RetryCondition` / `Stop` type hierarchy and helper constructors (`retry_if_exception_type`, `stop_after_attempt`, etc.)
- Fix `giveup` callback in `on_exception` decorator — exceptions matching `giveup` are now correctly re-raised
- Fix `wait_gen_kwargs` double-wrapping bug that broke extra kwargs (`interval`, `max_time`, etc.) in the functional API
- Add `backon.disable()` / `backon.enable()` global toggles
- Version now read dynamically from `importlib.metadata` (single source: `pyproject.toml`)

## 3.0.0 - 2026-06-28

- Fork backoff → backon
- Drop Python 3.7, 3.8, 3.9 (minimum 3.10)
- Use `time.monotonic()` instead of `datetime.datetime.now()` for elapsed time
- Replace Poetry with PDM (PEP 621 metadata)
- Add py.typed marker
- Modernize type hints (remove compat shims)
- Add GitHub Actions CI with matrix testing (3.10–3.14)
- Add pre-commit config with ruff
- Update PyPI publishing to use Trusted Publishing + attestations
