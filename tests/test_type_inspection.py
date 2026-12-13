"""Type facts belong to one walk and are refreshed for the next."""
import hashlib
from unittest.mock import patch
from ldr import fingerprint as fp, structure


def encode(value):
    walk = fp._Walk(fp.DEFAULT_BUDGET, True)
    out = hashlib.blake2b(digest_size=16)
    walk.encode(value, out)
    return out.hexdigest(), walk.visited, walk.partial


def test_one_namespace_proof_per_type_per_walk():
    class Item:
        def __init__(self, n): self.n = n
    values = [Item(n) for n in range(100)]
    real = structure._TYPE_DICT
    calls = []
    def namespace(cls):
        calls.append(cls)
        return real(cls)
    with patch.object(structure, '_TYPE_DICT', namespace):
        first = encode(values)
    assert sum(cls is Item for cls in calls) == 1
    Item.__module__ = 'edited'
    with patch.object(structure, '_TYPE_DICT', namespace):
        second = encode(values)
    assert sum(cls is Item for cls in calls) == 2
    assert first[0] != second[0]
    assert first[1:] == second[1:]


def test_replaced_slot_is_observed_on_next_walk():
    class Item:
        __slots__ = ('x', 'y')
    value = Item()
    value.x = 1
    value.y = 2
    before = encode([value, value])
    Item.x = Item.y
    after = encode([value, value])
    assert before[0] != after[0]


def test_inspection_is_nested_and_releases_strong_type_references():
    import gc
    import weakref
    class Item: pass
    ref = weakref.ref(Item)
    encode([Item(), Item()])
    del Item
    gc.collect()
    assert ref() is None


def test_another_thread_edit_during_walk_is_safe_and_next_walk_refreshes():
    import threading
    class Item:
        __slots__ = ('x', 'y')
    first, second = Item(), Item()
    first.x = second.x = 1
    first.y = second.y = 2
    edit, finished = threading.Event(), threading.Event()
    def change():
        edit.wait()
        Item.x = Item.y
        Item.__module__ = 'edited'
        finished.set()
    thread = threading.Thread(target=change)
    thread.start()
    original = fp.read
    count = 0
    def read(value, **kwargs):
        nonlocal count
        result = original(value, **kwargs)
        count += 1
        if count == 1:
            edit.set()
            finished.wait()
        return result
    try:
        with patch.object(fp, 'read', read):
            during = encode([first, second])
    finally:
        edit.set()
        thread.join()
    after = encode([first, second])
    assert during[1:] == after[1:]
    assert during[0] != after[0]


def test_cached_namespace_cannot_be_poisoned_after_its_key_proof():
    import gc
    calls = []
    class Item: pass
    namespace = gc.get_referents(type.__dict__['__dict__'].__get__(Item))[0]
    namespace.pop('__module__')
    class Key(str):
        def __hash__(self): return hash('__module__')
        def __eq__(self, other):
            calls.append(other)
            return False
    original = fp.read
    count = 0
    def read(value, **kwargs):
        nonlocal count
        result = original(value, **kwargs)
        count += 1
        if count == 1:
            namespace[Key('poison')] = 1
        return result
    with patch.object(fp, 'read', read):
        encode([Item(), Item()])
    assert calls == []
