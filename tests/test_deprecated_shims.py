"""The `backon._sync` and `backon._async` modules are deprecated shims."""

from __future__ import annotations

import importlib
import warnings

import pytest


@pytest.mark.parametrize("module_name", ["backon._sync", "backon._async"])
class TestDeprecatedShims:
    def test_importing_warns(self, module_name):
        module = importlib.import_module(module_name)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            importlib.reload(module)

        assert any(
            issubclass(warning.category, DeprecationWarning) for warning in caught
        )

    def test_retry_predicate_points_at_the_new_api(self, module_name):
        module = importlib.import_module(module_name)
        with pytest.raises(RuntimeError, match="on_predicate"):
            module.retry_predicate(lambda: None, None, None)

    def test_retry_exception_points_at_the_new_api(self, module_name):
        module = importlib.import_module(module_name)
        with pytest.raises(RuntimeError, match="on_exception"):
            module.retry_exception(lambda: None, None, ValueError)
