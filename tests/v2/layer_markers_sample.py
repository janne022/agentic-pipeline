"""Uses every invariant-layer marker; run by test_layer_executor with --strict-markers."""
import pytest

@getattr(pytest.mark, 'property-based')
def test_0():
    assert True

@getattr(pytest.mark, 'concurrency')
def test_1():
    assert True

@getattr(pytest.mark, 'recovery')
def test_2():
    assert True

@getattr(pytest.mark, 'model-checking')
def test_3():
    assert True

@getattr(pytest.mark, 'infrastructure-experiment')
def test_4():
    assert True
