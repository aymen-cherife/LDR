"""Frame argument reads preserve entry references, closure cells and missing slots."""
import sys
import pytest
from test_native_v2 import native


def test_argument_snapshot_reads_current_fast_locals_and_cell_arguments():
    module = native()
    def call(value, /, other=3, *args, **kwargs):
        def nested(): return value
        frame = sys._getframe()
        before = module._frame_arguments(frame, ('value', 'other', 'args', 'kwargs', 'missing'))
        assert before['value'] is value and before['args'] is args and before['kwargs'] is kwargs
        value = 'changed'
        after = module._frame_arguments(frame, ('value',))
        assert after == {'value': 'changed'}
        assert before['value'] is first
        assert 'missing' not in before
        return nested()
    first = object()
    assert call(first, other=7, flag=9) == 'changed'


def test_unbound_fast_local_is_omitted():
    module = native()
    def call(value):
        del value
        return module._frame_arguments(sys._getframe(), ('value',))
    assert call(1) == {}


def test_collecting_an_argument_does_not_call_its_hooks():
    module = native()
    class Value:
        def __getattribute__(self, name): raise AssertionError('program attribute hook')
        def __hash__(self): raise AssertionError('program hash hook')
        def __repr__(self): raise AssertionError('program repr hook')
    def call(value):
        return module._frame_arguments(sys._getframe(), ('value',))['value'] is value
    assert call(Value())


def test_invalid_frame_and_names_raise_without_dereferencing_them():
    module = native()
    with pytest.raises(TypeError): module._frame_arguments(object(), ('x',))
    with pytest.raises(TypeError): module._frame_arguments(sys._getframe(), (1,))
