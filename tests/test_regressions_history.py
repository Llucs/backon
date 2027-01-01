"""Regression tests for fixes that shipped without a test that would catch them.

Each test fails on the parent of the commit that fixed the bug.
"""

from __future__ import annotations

import pytest

import backon
from backon._common import _maybe_call


class TestWaitGeneratorPositionalArguments:
    """d1b5e85 / 0081a4e: _Wait.__call__ with positional arguments (#49)."""

    def test_instance_accepts_a_positional_argument(self):
        wait = backon.constant(interval=1)
        override = wait(0.05)
        assert override.next() == 0.05

    def test_positional_argument_does_not_duplicate_a_stored_kwarg(self):
        wait = backon.constant(interval=1)
        with pytest.raises(TypeError):
            backon.constant(interval=1, unexpected=2)
        # the stored kwarg is dropped for the position that was overridden
        assert wait(0.5).next() == 0.5


class TestMaybeCall:
    """6514c82: _maybe_call swallowed legitimate TypeError (#48)."""

    def test_propagates_a_type_error_raised_by_the_callee(self):
        def broken():
            raise TypeError("boom")

        with pytest.raises(TypeError, match="boom"):
            _maybe_call(broken)

    def test_returns_a_callable_that_rejects_the_given_arguments(self):
        def needs_two(a, b):
            return a + b

        assert _maybe_call(needs_two, 1) is needs_two


class TestCircularExceptionChain:
    """#42 was closed as fixed, but the walk had no cycle guard until 4.5.0."""

    def test_circular_cause_chain_terminates(self):
        from backon._state import Attempt, RetryState

        condition = backon.retry_if_exception_cause_type(ValueError)
        first = RuntimeError("first")
        second = RuntimeError("second")
        first.__cause__ = second
        second.__cause__ = first

        state = RetryState()
        state.outcome = Attempt(exception=first)
        assert condition(state) is False

    def test_circular_context_chain_terminates(self):
        from backon._state import Attempt, RetryState

        condition = backon.retry_if_exception_cause_type(KeyError)
        first = RuntimeError("first")
        second = RuntimeError("second")
        first.__context__ = second
        second.__context__ = first

        state = RetryState()
        state.outcome = Attempt(exception=first)
        assert condition(state) is False
