"""One invocation owns all recorder metadata and releases it together."""
import weakref
from ldr.tracer import Recorder


def test_all_metadata_has_one_invocation_owner():
    recorder = Recorder([])
    assert hasattr(recorder, '_invocations')
    old = ('_size_rows', '_receivers', '_immutable_inputs', '_timings',
           '_timing_frames', '_mutable_evidence', '_suspended_receivers',
           '_generator_refs', '_pending_generator_cleanup', 'suspended')
    assert not set(old).intersection(vars(recorder))
    assert recorder._invocation(7) is recorder._invocation(7)
    assert len(recorder._invocations) == 1


def test_release_clears_every_field_even_when_the_owner_is_referenced():
    class Value: pass
    value = Value()
    reference = weakref.ref(value)
    recorder = Recorder([])
    state = recorder._invocation(7)
    fields = ('sizes', 'receiver', 'immutable', 'timing', 'frame', 'mutable',
              'suspended_receiver', 'generator', 'pending_cleanup', 'suspended_entry')
    for name in fields:
        setattr(state, name, value)
    recorder._generator_ids.add(7)
    recorder._pending_cleanup_ids.add(7)
    del value
    assert reference() is not None
    recorder._release_frame(7)
    assert not recorder._invocations
    assert not recorder._generator_ids and not recorder._pending_cleanup_ids
    assert all(getattr(state, name) is None for name in fields)
    assert reference() is None
