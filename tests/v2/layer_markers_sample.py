"""Uses every invariant-layer marker; run by test_layer_executor with --strict-markers."""
import pytest

@getattr(pytest.mark, 'property-based')
def test_0():
    pass

@getattr(pytest.mark, 'concurrency')
def test_1():
    pass

@getattr(pytest.mark, 'recovery')
def test_2():
    pass

@getattr(pytest.mark, 'model-checking')
def test_3():
    pass

@getattr(pytest.mark, 'infrastructure-experiment')
def test_4():
    pass
