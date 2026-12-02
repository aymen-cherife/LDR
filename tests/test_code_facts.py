"""Immutable code metadata can be reused without caching captured values."""
from ldr.tracer import Recorder


def sample(self, x, /, y=1, *args, flag=False, **kwargs):
    pass


def test_argument_descriptor_is_reused_and_immutable():
    first = Recorder._argument_names(sample.__code__)
    assert first == ('self', 'x', 'y', 'flag', 'args', 'kwargs')
    assert Recorder._argument_names(sample.__code__) is first


def test_argument_descriptors_follow_replaced_code_fields():
    original = sample.__code__
    changed = original.replace(co_varnames=('cls', *original.co_varnames[1:]))
    assert Recorder._argument_names(changed)[0] == 'cls'
    assert Recorder._argument_names(original)[0] == 'self'


def test_cost_uses_existing_function_identity(monkeypatch):
    from ldr import tracer
    recorder = Recorder([])
    key = recorder._address_key(sample.__code__)[1]
    class Stream:
        def add_cost(self, identity, spent):
            assert identity is key
            assert spent == 3
    recorder.call_stream = Stream()
    monkeypatch.setattr(recorder, '_source_id', lambda filename: (_ for _ in ()).throw(
        AssertionError('cost identity was recomputed')))
    recorder._charge(sample.__code__, tracer.STATS.nodes - 3)


def test_argument_facts_do_not_hash_the_functions_constants():
    class Constant:
        def __hash__(self):
            raise AssertionError('argument metadata hashed a program constant')
    code = sample.__code__.replace(co_consts=(Constant(),))
    assert Recorder._argument_names(code) == ('self', 'x', 'y', 'flag', 'args', 'kwargs')


def test_cached_cost_identity_needs_no_second_address_helper(monkeypatch):
    from ldr import tracer
    recorder = Recorder([])
    identity = recorder._address_key(sample.__code__)[1]
    class Stream:
        def add_cost(self, function, nodes):
            assert function is identity
            assert nodes == 1
    recorder.call_stream = Stream()
    def recomputed(code):
        raise AssertionError('cached cost reentered the address helper')
    monkeypatch.setattr(recorder, '_address_key', recomputed)
    recorder._charge(sample.__code__, tracer.STATS.nodes - 1)
